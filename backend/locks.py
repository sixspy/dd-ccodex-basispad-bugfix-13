"""写路径资源锁。"""
from __future__ import annotations

import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/locks", tags=["locks"])


class LockBody(BaseModel):
    resource: str
    reason: str = ""
    ttl_sec: int = 120


def claim_lock(conn, resource: str, holder: str, reason: str = "", ttl_sec: int = 120) -> bool:
    """原子抢锁：单条 UPSERT 抢占唯一 resource，靠 rowcount 判断成败。

    存活锁（未过期）一律不可被覆盖——同 holder 的并发第二请求同样会被拒，
    这正是「同票撮合互斥」需要的口径：同票同一时刻只允许一路正式撮合。
    过期锁允许被抢占（reclaim），返回 True。返回 False 即争用败方。
    """
    now = time.time()
    cur = conn.execute(
        "INSERT INTO write_locks(resource,holder,reason,expires_at) VALUES(?,?,?,?)"
        " ON CONFLICT(resource) DO UPDATE SET"
        " holder=excluded.holder, reason=excluded.reason, expires_at=excluded.expires_at"
        " WHERE write_locks.expires_at <= ?",
        (resource, holder, reason, now + ttl_sec, now),
    )
    return cur.rowcount == 1


def acquire_lock(conn, resource: str, holder: str, reason: str = "", ttl_sec: int = 120) -> None:
    now = time.time()
    conn.execute("DELETE FROM write_locks WHERE expires_at < ?", (now,))
    if claim_lock(conn, resource, holder, reason, ttl_sec):
        return
    row = conn.execute("SELECT * FROM write_locks WHERE resource=?", (resource,)).fetchone()
    winner = row["holder"] if row else "unknown"
    raise HTTPException(409, f"资源锁定中: {resource} by {winner}")


def release_lock(conn, resource: str, holder: str) -> None:
    conn.execute("DELETE FROM write_locks WHERE resource=? AND holder=?", (resource, holder))


@router.get("")
def list_locks(user=Depends(current_user)):
    with connect() as conn:
        rows = conn.execute("SELECT * FROM write_locks ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


@router.post("/acquire")
def api_acquire(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        acquire_lock(conn, body.resource, user["username"], body.reason, body.ttl_sec)
        conn.commit()
    return {"ok": True, "resource": body.resource, "holder": user["username"]}


@router.post("/release")
def api_release(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        release_lock(conn, body.resource, user["username"])
        conn.commit()
    return {"ok": True}
