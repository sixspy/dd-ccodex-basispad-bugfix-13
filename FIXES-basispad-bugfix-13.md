# basispad-bugfix-13 · 同票双撮无锁双成

**枪号**：basispad-bugfix-13
**领域**：其它垂类行业 · web3 区块链 量化交易
**缺陷锁定**：`同票撮合互斥` —— 同票并发撮合双成，败方零正式。

## 一、缺陷

`POST /api/matcher/match` 在撮合前**未占用 `ticket:<id>` 票锁**，两路会话可同时读到
同一张 `status=open` 的委托单，各自写入正式成交：

- 成交回报出现**同票两行正式成交并存**；
- 仓位按两笔累加，**仓位翻倍**（种子复现：50 → 450，成交量 400 > 单量 200）；
- 委托 `filled_qty` 被后写覆盖（丢更新）。

根因落点唯一：`backend/matcher_svc.py` 撮合口未 `claim_lock`；`backend/locks.py`
旧 `acquire_lock` 为「删-查-写」三步，非原子，且同 holder 并发第二路会被视作可重入。

## 二、修复口径（甲路径，两边不混用）

- **甲路径**：败方**整笔拒写**并记争用。
- 本次只走甲，未实现乙（影子草案）。两路不得混用；本修叙事独自封存。

### 锁键与两路会话（交班）

- 锁键：`ticket:<ticket_id>`（例：`ticket:5`），落 `write_locks.resource`。
- 抢锁：`claim_lock()` 单条 UPSERT，靠 `rowcount==1` 判成败——存活锁不可被覆盖，
  同 holder 的并发第二路同样被拒。抢到后立即 `commit()` 使锁对另一路可见。
- 败方：`HTTP 409`，响应无成交体/成功旗；写
  `audit_logs(action='contention', entity='ticket', entity_id=<id>, detail='lock=ticket:<id> loser=<败方> holder=<持有者> reason=match')`，
  经 `GET /api/audit` 可查。
- 正式写：成交行、委托 `filled_qty/status`、仓位、保证金同一事务提交（跨表成交）。

## 三、三轨红测（红齐后修，已全绿）

| 轨 | 文件 | 失败口径 | 现状 |
|---|---|---|---|
| 东 | `tests/bug_tkt_duel_red.py` | 同票两行正式成交并存 | 恰一路成功、正式成交只一行 |
| 南 | `tests/bug_tkt_pos_fake.py` | 仓位页把双成当单笔合法（假绿） | 仓位只更新一次单笔量 |
| 西 | `tests/bug_tkt_race.py` | 双会话抢票锁无锁双成 | 恰一路成功，败方 409 零正式 + 争用痕 |

复现夹具：`tests/duel_pack.py` 的 `duel_ticket_match_pack`（同票双会话同时撮合压锁）。
确定性交错：读单闸（两路都读到旧单）+ 成交号排序闸（后到者等先到者提交，避免撞号假象）。

## 四、改动面（仅授权内）

- `backend/locks.py`：新增原子 `claim_lock`；`acquire_lock` 改为基于 `claim_lock` 的原子抢锁。
- `backend/matcher_svc.py`：撮合口抢 `ticket:<id>` 票锁，败方整笔拒写 + 争用痕；成交号改用
  `MAX(流水)+1` 并对跨票并发做有界重算，堵 `fills.code` 唯一键撞号。
- `pytest.ini`：纳入 `bug_tkt_*.py` 收集（缺陷夹具按枪号命名）。
- `tests/duel_pack.py`、`tests/bug_tkt_{duel_red,pos_fake,race}.py`：新增。
- 五页核对：委托撮合、成交回报、策略纸面簿、时间线、总览——数据一致，无翻倍。
  争用痕经审计链路（`/api/audit`）可查；未改时间线页/总览页代码。

## 五、复核

```bash
PYTHONPATH=backend python -m pytest tests/ -q      # 12 passed
```

真实 uvicorn 压测（30 路同票并发）：恰 1 路成功，败方全 409 零正式，正式成交 1 行，仓位零翻倍。

## 六、边界与未做

- 未改 `scripts/_build_basispad.py`（母仓生成器，另行工序；重建前需同步本节口径，否则回退缺陷）。
- 未实现乙路径（影子草案）。
- `connect()` 未设 `busy_timeout`；高并发下 SQLite 写锁可能互等，属既有特性，未在本修范围内改动。
