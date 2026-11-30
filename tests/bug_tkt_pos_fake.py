"""修轨南：仓位页不得把「同票双成」当成单笔合法（失败测乙）。

失败现象（未修时）：仓位只被写成单笔成交量（朝一笔合法成交的方向），页面假绿。
修复后：仓位更新次数恰为一次，数量等于单笔成交量，与正式成交行一一对应。
"""
from __future__ import annotations

import pytest

from duel_pack import duel_client, duel_ticket_match_pack, login, make_open_ticket
import db as dbmod


@pytest.fixture(scope="module")
def client(duel_client):
    return duel_client


def test_position_page_not_fooled_by_double_fill(client):
    trader = login(client, "trader", "trader123")
    admin = login(client, "admin", "admin123")

    sleeve_id, instrument_id = 1, 1
    with dbmod.connect() as conn:
        row = conn.execute(
            "SELECT qty FROM positions WHERE sleeve_id=? AND instrument_id=?",
            (sleeve_id, instrument_id),
        ).fetchone()
        qty_before = row["qty"] if row else 0.0
        fills_before = conn.execute(
            "SELECT COUNT(*) c FROM fills WHERE sleeve_id=? AND instrument_id=?",
            (sleeve_id, instrument_id),
        ).fetchone()["c"]

    qty = 0.1
    ticket = make_open_ticket(
        client, trader, "DUEL-SOUTH-01",
        sleeve_id=sleeve_id, instrument_id=instrument_id, qty=qty,
    )
    results = duel_ticket_match_pack(client, trader, admin, ticket["id"])
    ok = [r for r in results if r["status"] == 200]
    assert len(ok) == 1, f"应恰一路成功，实际 {results}"

    with dbmod.connect() as conn:
        pos = conn.execute(
            "SELECT * FROM positions WHERE sleeve_id=? AND instrument_id=?",
            (sleeve_id, instrument_id),
        ).fetchone()
        fills_after = conn.execute(
            "SELECT COUNT(*) c FROM fills WHERE sleeve_id=? AND instrument_id=?",
            (sleeve_id, instrument_id),
        ).fetchone()["c"]

    # 失败测乙：仓位页把「双成」当单笔合法 —— 修复后仓位只朝单笔成交量更新一次。
    assert pos is not None
    assert abs((pos["qty"] - qty_before) - qty) < 1e-9, (
        f"仓位应只更新一次单笔量 {qty}，实际增量 {pos['qty'] - qty_before}"
    )
    # 正式成交行相对基线的增量也只允许一行。
    assert fills_after - fills_before == 1, "正式成交行只允许新增一行"
