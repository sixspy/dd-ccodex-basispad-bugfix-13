"""修轨西：双会话抢「同票撮合互斥」票锁，无锁双成须被拦（争用失败测）。

失败现象（未修时）：两路都成功、都落正式成交 —— 票锁形同虚设。
修复后：恰一路抢到 `ticket:<id>` 票锁并成功；败方零正式写，且留下可查的争用痕
（audit `/api/audit` 中 action=contention，明示锁键与两路会话）。
"""
from __future__ import annotations

import pytest

from duel_pack import duel_client, duel_ticket_match_pack, login, make_open_ticket
import db as dbmod


@pytest.fixture(scope="module")
def client(duel_client):
    return duel_client


def _contention_events(conn, ticket_id):
    rows = conn.execute(
        "SELECT * FROM audit_logs WHERE action='contention' AND entity='ticket' AND entity_id=?",
        (str(ticket_id),),
    ).fetchall()
    return [dict(r) for r in rows]


def test_duel_contends_for_ticket_lock_败方零正式(client):
    trader = login(client, "trader", "trader123")
    admin = login(client, "admin", "admin123")

    ticket = make_open_ticket(client, trader, "DUEL-WEST-01", qty=0.1)
    tid = ticket["id"]

    results = duel_ticket_match_pack(client, trader, admin, tid)
    ok = [r for r in results if r["status"] == 200]
    rejected = [r for r in results if r["status"] != 200]

    # 争用失败测：无锁双成 —— 修复后恰一路成功。
    assert len(ok) == 1, f"无锁双成未被拦，实际 {results}"
    assert len(rejected) == 1

    # 争用痕须可查且不得成功旗：败方响应不得含成功旗/成交体。
    loser = rejected[0]
    assert loser["status"] == 409, f"败方应为 409 争用拒绝，实际 {loser}"
    body = loser["body"]
    if isinstance(body, dict):
        assert "fill" not in body and body.get("ticket_status") not in ("filled", "partial")

    with dbmod.connect() as conn:
        fills = conn.execute(
            "SELECT * FROM fills WHERE ticket_id=? AND source='matcher'", (tid,)
        ).fetchall()
        assert len(fills) == 1, f"败方零正式：应只一行正式成交，实际 {len(fills)}"

        events = _contention_events(conn, tid)
        assert events, "失败测：争用痕缺失（audit action=contention 未落）"
        detail = events[0]["detail"]
        # 交班写清锁键与两路会话：锁键 + 败方 + 持有者三要素都要可查。
        assert f"ticket:{tid}" in detail, f"争用痕须写锁键，实际 {detail}"
        loser_name = "trader" if loser["session"] == 0 else "admin"
        assert f"loser={loser_name}" in detail, f"争用痕须写败方会话，实际 {detail}"
        assert "holder=" in detail, f"争用痕须写持有者会话，实际 {detail}"

    # 争用痕须经审计链路可查（交班可见），且不得成功旗。
    ledger = client.get("/api/audit", headers=trader, params={"limit": 500}).json()
    cont_events = [
        e for e in ledger
        if e["action"] == "contention" and e["entity"] == "ticket" and e["entity_id"] == str(tid)
    ]
    assert cont_events, "争用痕未进入审计链路"
    assert any(f"ticket:{tid}" in (e.get("detail") or "") for e in cont_events)
