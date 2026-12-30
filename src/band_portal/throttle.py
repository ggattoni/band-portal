"""Slow down repeated login failures."""

import ipaddress
import sqlite3
import time

from band_portal.db import transaction

# One visitor's failures at one account are limited most. All failures at an account
# have a far higher limit, or anyone could keep a member out by failing on purpose.
VISITOR_LIMIT = 8
ADDRESS_LIMIT = 30
ACCOUNT_LIMIT = 300
MAX_WAIT = 15 * 60
FORGET_AFTER = 24 * 60 * 60


def keys(username: str, address: str) -> dict[str, int]:
    """Return the counters for a login attempt, each with its limit."""
    try:
        ip = ipaddress.ip_address(address)
        if ip.version == 6:  # one visitor usually controls a whole /64
            address = str(ipaddress.ip_network((ip, 64), strict=False))
    except ValueError:
        pass
    account = username.lower()[:64]
    return {
        f"visitor:{address} {account}": VISITOR_LIMIT,
        f"account:{account}": ACCOUNT_LIMIT,
        f"address:{address}": ADDRESS_LIMIT,
    }


def begin(db: sqlite3.Connection, limits: dict[str, int]) -> int:
    """Count an attempt as failed before checking it.

    Counting first means parallel guesses can't slip under the limit.

    Returns:
        Seconds to wait, or 0 if the attempt may go ahead.
    """
    now = int(time.time())
    with transaction(db):
        db.execute("DELETE FROM throttle WHERE last_at < ?", (now - FORGET_AFTER,))
        rows = {
            key: db.execute("SELECT * FROM throttle WHERE key = ?", (key,)).fetchone()
            for key in limits
        }
        wait = max(
            (row["blocked_until"] - now for row in rows.values() if row), default=0
        )
        if wait > 0:
            return wait
        for key, limit in limits.items():
            row = rows[key]
            failures = (row["failures"] if row else 0) + 1
            over = failures - limit
            pause = min(60 * 2 ** min(over, 10), MAX_WAIT) if over >= 0 else 0
            db.execute(
                "INSERT OR REPLACE INTO throttle VALUES (?, ?, ?, ?)",
                (key, failures, now, now + pause),
            )
    return 0


def succeeded(db: sqlite3.Connection, limits: dict[str, int]) -> None:
    """Take back the failure counted by `begin`.

    The account starts afresh. The address only gets this attempt back, so
    someone with an account can't use it to clear their guesses at others.
    """
    visitor, account, address = limits
    with transaction(db):
        db.execute("DELETE FROM throttle WHERE key IN (?, ?)", (visitor, account))
        db.execute(
            "UPDATE throttle SET failures = max(failures - 1, 0), blocked_until = 0"
            " WHERE key = ?",
            (address,),
        )
