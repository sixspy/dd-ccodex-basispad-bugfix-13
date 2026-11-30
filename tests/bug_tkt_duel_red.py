"""修轨东：同票双会话同时撮合，正式成交只准一行（失败测甲）。

失败现象（未修时）：同一 ticket 出现两行正式成交并存，`filled_qty` 被写成单笔
（丢更新），仓位翻倍。修复后：恰一路成功、另一路被拒，正式成交只余一行。
"""
from __future__ import annotations

import pytest

from duel_pack import duel_client, duel_ticket_match_pack, login, make_open_ticket


@pytest.fixture(scope="module")
def client(duel_client):
    return duel_client


def test_same_ticket_duel_writes_exactly_one_official_fill(client):
    trader = login(client, "trader", "trader123")
    admin = login(client, "admin", "admin123")

    ticket = make_open_ticket(client, trader, "DUEL-EAST-01", qty=0.1)
    tid = ticket["id"]

    results = duel_ticket_match_pack(client, trader, admin, tid)

    ok = [r for r in results if r["status"] == 200]
    rejected = [r for r in results if r["status"] != 200]
    # 甲口径：恰一路成功，另一路整笔拒写。
    assert len(ok) == 1, f"应恰一路成功，实际 {results}"
    assert len(rejected) == 1, f"另一路应被拒，实际 {results}"

    # 失败测甲：同票两行正式成交并存 —— 修复后不得并存。
    detail = client.get(f"/api/tickets/{tid}", headers=trader).json()
    official = [f for f in detail["fills"] if f["source"] == "matcher"]
    assert len(official) == 1, f"同票正式成交应只一行，实际 {official}"

    total_qty = sum(f["qty"] for f in official)
    assert abs(total_qty - ticket["qty"]) < 1e-9, "正式成交量不得超发"
    assert abs(detail["filled_qty"] - ticket["qty"]) < 1e-9
    assert detail["status"] == "filled"
