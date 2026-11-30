"""bugfix-13 复现夹具：同票双会话同时撮合（duel_ticket_match_pack）。

该夹具刻意制造「两路会话同时进入撮合口径」的确定性交错，让缺陷稳定复现、
修复后稳定转绿，不靠 sleep 赌时序：

1. 读单闸（ticket SELECT）：两路都必须先读到同一张 status=open 的委托单，才放行。
   这正是无锁双撮的窗口——两路都读到未成交的旧状态。修复后败方在抢票锁那一步
   就被拦下，根本到不了读单闸；闸门超时放行，不会死锁。
2. 成交号排序闸（fills COUNT）：先到者立即放行并成为 leader，后到者等 leader
   提交后才继续。这样两路各自拿到不同的成交编码，双写都能落库，缺陷呈现为
   「同票两行正式成交并存 + 仓位翻倍」，而不是撞唯一键的假象。
   修复后只剩一路到达此闸，直接放行。
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("BASISPAD_TEST", "1")

import db as dbmod  # noqa: E402

import matcher_svc  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402

_TICKET_SELECT = "select * from tickets where id=?"
_FILL_COUNT_SELECT = "select count(*) c from fills"


@pytest.fixture(scope="module")
def duel_client(tmp_path_factory):
    """每个测试模块独立的临时库，跑完恢复 DB_PATH，避免污染其它测试。"""
    old_path = dbmod.DB_PATH
    dbmod.DB_PATH = tmp_path_factory.mktemp("duel") / "duel.db"
    try:
        dbmod.init_db()
        with TestClient(app) as c:
            yield c
    finally:
        dbmod.DB_PATH = old_path


def login(client, username="trader", password="trader123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def make_open_ticket(client, headers, code, *, sleeve_id=1, instrument_id=1,
                     side="buy", price=67000.0, qty=0.1, leverage=5):
    r = client.post(
        "/api/tickets",
        headers=headers,
        json={
            "code": code,
            "sleeve_id": sleeve_id,
            "instrument_id": instrument_id,
            "side": side,
            "order_type": "limit",
            "price": price,
            "qty": qty,
            "leverage": leverage,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


class _BarrierGate:
    """两方读单闸；超时即破闸放行（败方到不了这里的场景）。"""

    def __init__(self, parties: int, timeout: float):
        self._barrier = threading.Barrier(parties, timeout=timeout)

    def wait(self) -> bool:
        try:
            self._barrier.wait()
            return True
        except threading.BrokenBarrierError:
            return False


class _OrderGate:
    """成交号排序闸：先到者 leader 放行，后到者等 leader 提交。"""

    def __init__(self, timeout: float):
        self._lock = threading.Lock()
        self._leader_done: threading.Event | None = None
        self._timeout = timeout

    def arrive(self):
        with self._lock:
            if self._leader_done is None:
                self._leader_done = threading.Event()
                return "leader", self._leader_done
            return "follower", self._leader_done

    def wait_leader(self, ev: threading.Event) -> None:
        ev.wait(self._timeout)


class _DuelConn:
    """包一层连接：读单闸 + 成交号排序闸。"""

    def __init__(self, real, read_gate: _BarrierGate, order_gate: _OrderGate):
        self._real = real
        self._read_gate = read_gate
        self._order_gate = order_gate
        self._leader_event: threading.Event | None = None

    def execute(self, sql, parameters=(), *a, **k):
        low = sql.strip().lower()
        if low == _TICKET_SELECT:
            self._read_gate.wait()
        elif low.startswith(_FILL_COUNT_SELECT):
            role, ev = self._order_gate.arrive()
            if role == "follower":
                self._order_gate.wait_leader(ev)
            else:
                self._leader_event = ev
        return self._real.execute(sql, parameters, *a, **k)

    def commit(self):
        try:
            return self._real.commit()
        finally:
            if self._leader_event is not None:
                self._leader_event.set()
                self._leader_event = None

    def rollback(self):
        return self._real.rollback()

    def close(self):
        return self._real.close()

    def __enter__(self):
        self._real.__enter__()
        return self

    def __exit__(self, *exc):
        return self._real.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._real, name)


def duel_ticket_match_pack(client, headers_a, headers_b, ticket_id, *,
                           read_wait=0.8, join_timeout=30.0):
    """同票双会话同时撮合压锁。

    返回按入参顺序排列的 [{session, status, body}, ...]；调用方断言「恰一成功、
    一被拒」以及落库口径（正式成交行数、仓位单次更新、争用痕）。
    """
    real_connect = matcher_svc.connect
    read_gate = _BarrierGate(2, timeout=read_wait)
    order_gate = _OrderGate(timeout=10.0)

    def factory():
        return _DuelConn(real_connect(), read_gate, order_gate)

    matcher_svc.connect = factory
    start = threading.Barrier(2)
    results: list[dict | None] = [None, None]

    def run(idx: int, headers):
        start.wait()
        resp = client.post("/api/matcher/match", headers=headers, json={"ticket_id": ticket_id})
        try:
            body = resp.json()
        except Exception:  # pragma: no cover - 非 JSON 兜底
            body = resp.text
        results[idx] = {"session": idx, "status": resp.status_code, "body": body}

    threads = [
        threading.Thread(target=run, args=(0, headers_a), daemon=True),
        threading.Thread(target=run, args=(1, headers_b), daemon=True),
    ]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(join_timeout)
    finally:
        matcher_svc.connect = real_connect

    assert all(r is not None for r in results), "双请求未全部返回"
    return results
