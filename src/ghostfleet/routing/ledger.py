"""Quota and spend ledger.

Two separate books:
  * quota: free allowances per provider (Cloudflare neurons, Simular credits). Never converted to USD.
  * spend: USD charged per Work Order, in integer micro-dollars.

Every write carries an idempotency key, so replaying a call after a crash cannot double-charge.
This is domain data only. Job state belongs to the PDX Artifact Engine.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Protocol

_SCHEMA = """
CREATE TABLE IF NOT EXISTS quota_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider_id TEXT NOT NULL,
    unit TEXT NOT NULL,
    delta INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('grant', 'consume')),
    idem_key TEXT NOT NULL UNIQUE,
    CHECK ((kind = 'grant' AND delta > 0) OR (kind = 'consume' AND delta < 0))
);
CREATE TABLE IF NOT EXISTS spend_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_order_id TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    usd_micro INTEGER NOT NULL CHECK (usd_micro > 0),
    idem_key TEXT NOT NULL UNIQUE
);
"""


class QuotaExceeded(Exception):
    """The provider's free allowance cannot cover the requested units."""


class SpendExceeded(Exception):
    """The charge would push a Work Order past its max_usd."""


class LedgerView(Protocol):
    """Read-only view the router depends on."""

    def remaining(self, provider_id: str) -> int | None: ...

    def spent_micro(self, work_order_id: str) -> int: ...


class Ledger:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self._db = sqlite3.connect(str(path), isolation_level=None)
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    # ---- quota ----------------------------------------------------------------------------
    def grant(self, provider_id: str, unit: str, amount: int, idem_key: str) -> int:
        """Add an allowance (for example, the day's neurons). Replaying the same key changes nothing."""
        if amount <= 0:
            raise ValueError("grant must be positive")
        self._insert_quota(provider_id, unit, amount, "grant", idem_key)
        return self.remaining(provider_id) or 0

    def consume(self, provider_id: str, unit: str, amount: int, idem_key: str) -> int:
        """Use allowance. Raises QuotaExceeded rather than going negative. Returns the new balance."""
        if amount <= 0:
            raise ValueError("consume must be positive")
        self._db.execute("BEGIN IMMEDIATE")
        try:
            if self._key_exists("quota_events", idem_key):
                self._db.execute("COMMIT")
                return self.remaining(provider_id) or 0
            balance = self._balance(provider_id)
            if balance is None or balance < amount:
                raise QuotaExceeded(f"{provider_id}: need {amount} {unit}, have {balance or 0}")
            self._db.execute(
                "INSERT INTO quota_events(provider_id, unit, delta, kind, idem_key) VALUES (?, ?, ?, 'consume', ?)",
                (provider_id, unit, -amount, idem_key),
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        return self.remaining(provider_id) or 0

    def remaining(self, provider_id: str) -> int | None:
        """Units left, or None when no allowance has ever been recorded (untracked)."""
        return self._balance(provider_id)

    def has_event(self, idem_key: str) -> bool:
        return self._key_exists("quota_events", idem_key) or self._key_exists("spend_events", idem_key)

    def sync_balance(self, provider_id: str, unit: str, observed: int, idem_key: str) -> int:
        """Move the tracked balance to a value observed from the provider (for example, credits left).

        Records the difference as a grant or a consumption, so the history stays auditable.
        """
        if observed < 0:
            raise ValueError("observed balance must not be negative")
        current = self.remaining(provider_id) or 0
        if observed > current:
            return self.grant(provider_id, unit, observed - current, idem_key)
        if observed < current:
            return self.consume(provider_id, unit, current - observed, idem_key)
        return current

    # ---- spend ----------------------------------------------------------------------------
    def record_spend(
        self, work_order_id: str, provider_id: str, usd_micro: int, max_usd_micro: int, idem_key: str
    ) -> int:
        """Charge USD against a Work Order. Raises SpendExceeded rather than passing the cap."""
        if usd_micro <= 0:
            raise ValueError("spend must be positive")
        self._db.execute("BEGIN IMMEDIATE")
        try:
            if self._key_exists("spend_events", idem_key):
                self._db.execute("COMMIT")
                return self.spent_micro(work_order_id)
            if self.spent_micro(work_order_id) + usd_micro > max_usd_micro:
                raise SpendExceeded(f"{work_order_id}: charge of {usd_micro} micro-USD exceeds cap {max_usd_micro}")
            self._db.execute(
                "INSERT INTO spend_events(work_order_id, provider_id, usd_micro, idem_key) VALUES (?, ?, ?, ?)",
                (work_order_id, provider_id, usd_micro, idem_key),
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        return self.spent_micro(work_order_id)

    def spent_micro(self, work_order_id: str) -> int:
        row = self._db.execute(
            "SELECT COALESCE(SUM(usd_micro), 0) FROM spend_events WHERE work_order_id = ?", (work_order_id,)
        ).fetchone()
        return int(row[0])

    # ---- internals ------------------------------------------------------------------------
    def _balance(self, provider_id: str) -> int | None:
        row = self._db.execute(
            "SELECT SUM(delta), COUNT(*) FROM quota_events WHERE provider_id = ?", (provider_id,)
        ).fetchone()
        return None if row[1] == 0 else int(row[0])

    def _key_exists(self, table: str, idem_key: str) -> bool:
        row = self._db.execute(f"SELECT 1 FROM {table} WHERE idem_key = ?", (idem_key,)).fetchone()  # noqa: S608
        return row is not None

    def _insert_quota(self, provider_id: str, unit: str, delta: int, kind: str, idem_key: str) -> None:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            if not self._key_exists("quota_events", idem_key):
                self._db.execute(
                    "INSERT INTO quota_events(provider_id, unit, delta, kind, idem_key) VALUES (?, ?, ?, ?, ?)",
                    (provider_id, unit, delta, kind, idem_key),
                )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
