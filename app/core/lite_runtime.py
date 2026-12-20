"""Bound admission before SSE starts. SQLite keeps counters across single-worker restarts."""

import asyncio
import os
import sqlite3
import time
from collections import OrderedDict, deque
from contextlib import closing
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request

from app.api.security import AuthUser, get_current_user
from app.core.model_usage import ModelUsage
from app.core.workspace_models import directory, load_models

LITE = os.getenv("SHOPKEEPER_MODE") == "lite"
LIMIT = int(os.getenv("DAILY_QUERY_LIMIT", "20"))
MAX_ACTIVE = max(1, int(os.getenv("MAX_CONCURRENT_QUERIES", "2")))
PENDING = max(0, int(os.getenv("MAX_PENDING_QUERIES", "5")))
slots = asyncio.Semaphore(MAX_ACTIVE)
waiting = 0
windows = OrderedDict()


def throttle(key, maximum, seconds):
    now = time.monotonic()
    hits = windows.setdefault(key, deque())
    windows.move_to_end(key)
    if len(windows) > 4096:
        windows.popitem(last=False)
    while hits and hits[0] <= now - seconds:
        hits.popleft()
    if len(hits) >= maximum:
        return False
    hits.append(now)
    return True


def allowed(request: Request):
    ip = request.headers.get("x-shopkeeper-ip") or (
        request.client.host if request.client else "-"
    )
    path = request.url.path.rstrip("/")
    if path in ("/api/auth/login", "/api/auth/register") and not throttle(
        ("login", ip), 8, 60
    ):
        return False
    return throttle(("api", ip), 120, 60)


def today():
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def open_stats():
    root = directory().parent
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "usage.sqlite3", timeout=2)
    db.execute("""CREATE TABLE IF NOT EXISTS usage(day TEXT, name TEXT, turns INTEGER DEFAULT 0,
                calls INTEGER DEFAULT 0,tokens INTEGER DEFAULT 0,reported INTEGER DEFAULT 0,
                PRIMARY KEY(day,name))""")
    return db


def reserve(day, name):
    with closing(open_stats()) as db, db:
        db.execute("DELETE FROM usage WHERE day < date(?, '-30 days')", (day,))
        db.execute("INSERT OR IGNORE INTO usage(day,name) VALUES(?,?)", (day, name))
        if (
            db.execute(
                "UPDATE usage SET turns=turns+1 WHERE day=? AND name=? AND turns<?",
                (day, name, LIMIT),
            ).rowcount
            != 1
        ):
            raise HTTPException(429, "今日问数额度已用完，北京时间零点重置")


def usage_report():
    with closing(open_stats()) as db:
        db.row_factory = sqlite3.Row
        return {
            "day": today(),
            "limit": LIMIT,
            "active": MAX_ACTIVE,
            "queue": PENDING,
            "rows": [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM usage WHERE day=? ORDER BY turns DESC", (today(),)
                )
            ],
        }


async def query_budget(user: AuthUser = Depends(get_current_user)):
    global waiting
    if not LITE:
        yield None
        return
    if not load_models().key:
        raise HTTPException(400, "请联系管理员在侧栏「模型配置」中填写 API Key")
    if slots.locked() and waiting >= PENDING:
        raise HTTPException(429, "问数队列已满，请稍后重试")
    waiting += 1
    try:
        if slots.locked():
            await asyncio.wait_for(slots.acquire(), timeout=30)
        else:
            await slots.acquire()
    except TimeoutError:
        raise HTTPException(429, "排队超时，请稍后重试") from None
    finally:
        waiting -= 1
    try:
        # Recheck the account after queueing.
        await get_current_user(user)
        day = today()
        usage = ModelUsage()
        reserve(day, user.username)
        try:
            yield usage
        finally:
            with closing(open_stats()) as db, db:
                db.execute(
                    "UPDATE usage SET calls=calls+?,tokens=tokens+?,reported=reported+? WHERE name=? AND day=?",
                    (usage.calls, usage.tokens, usage.reported, user.username, day),
                )
    finally:
        slots.release()
