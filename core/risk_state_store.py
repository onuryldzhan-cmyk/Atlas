"""Durable Phase-3 accounting state restoration boundary."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RestoredRiskState:
    accounting_day_utc: date
    realized_daily_pnl: Decimal
    peak_equity: Decimal
    current_equity: Decimal
    policy_version: str
    # T029-F1 (owner 2026-11-13: 'Hepsini kapat, eksiyi kaydet, kilitle'): set for good once an equity at or below
    # zero has been recorded. A later profitable close does not clear it; only the owner's new book does.
    depleted: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.depleted, bool):
            raise ValueError("depleted must be a bool")
        for name in ("realized_daily_pnl", "peak_equity", "current_equity"):
            value = getattr(self, name)
            if isinstance(value, float):
                raise ValueError(f"{name} must not be float")
            try:
                value = value if isinstance(value, Decimal) else Decimal(str(value))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise ValueError(f"invalid {name}") from exc
            if not value.is_finite():
                raise ValueError(f"{name} must be finite")
            # T029-F1 (owner 2026-11-13): the peak is always positive. The current equity may be at or below
            # zero in the record itself - a leveraged book can lose more than it holds - but the store refuses
            # such a record unless its caller says the book is leveraged (``allow_non_positive_equity``).
            if name == "peak_equity" and value <= 0:
                raise ValueError(f"{name} must be positive")
            object.__setattr__(self, name, value)
        if self.peak_equity < self.current_equity:
            raise ValueError("peak equity cannot be below current equity")
        if self.current_equity <= 0:
            object.__setattr__(self, "depleted", True)
        if not self.policy_version:
            raise ValueError("policy_version is required")

    @property
    def drawdown_amount(self) -> Decimal:
        return self.peak_equity - self.current_equity

    @property
    def drawdown_pct(self) -> Decimal:
        return self.drawdown_amount / self.peak_equity

    def to_dict(self) -> dict[str, str]:
        payload = {"accounting_day_utc": self.accounting_day_utc.isoformat(),
                   "realized_daily_pnl": str(self.realized_daily_pnl),
                   "peak_equity": str(self.peak_equity), "current_equity": str(self.current_equity),
                   "policy_version": self.policy_version}
        if self.depleted:
            # written only when set, so every record of an account that was never depleted is byte-for-byte
            # what it always was
            payload["depleted"] = "true"
        return payload


class JsonRiskStateStore:
    SCHEMA = "atlas-risk-accounting-state-v1"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def initialize(self, value: RestoredRiskState) -> None:
        """Create initial durable state. Never overwrites an existing file.

        This is the explicit-bootstrap counterpart to
        JsonReservationStore.initialize_empty() and
        FinancialStateStore.initialize(): callers that need a fresh
        accounting day 0 must construct RestoredRiskState themselves and
        pass it in, rather than this store fabricating one.
        """
        if self.path.exists():
            raise FileExistsError(self.path)
        self.save(value)

    @staticmethod
    def _depleted_marker(payload: dict[str, Any]) -> bool:
        """Absent (never depleted) or exactly "true"; anything else is not a record this store wrote."""
        if "depleted" not in payload:
            return False
        if payload["depleted"] != "true":
            raise ValueError("invalid depleted marker")
        return True

    @staticmethod
    def _require_accountable(value: RestoredRiskState, allow_non_positive_equity: bool) -> None:
        if (value.current_equity <= 0 or value.depleted) and not allow_non_positive_equity:
            raise ValueError("current_equity must be positive")

    def load(self, *, expected_policy_version: str, today_utc: date,
             allow_non_positive_equity: bool = False) -> RestoredRiskState:
        payload: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        if payload.get("schema") != self.SCHEMA:
            raise ValueError("unsupported risk-state schema")
        value = RestoredRiskState(
            date.fromisoformat(str(payload["accounting_day_utc"])),
            Decimal(str(payload["realized_daily_pnl"])), Decimal(str(payload["peak_equity"])),
            Decimal(str(payload["current_equity"])), str(payload["policy_version"]),
            self._depleted_marker(payload),
        )
        self._require_accountable(value, allow_non_positive_equity)
        if value.policy_version != expected_policy_version:
            raise ValueError("risk policy version mismatch")
        if value.accounting_day_utc > today_utc:
            raise ValueError("risk state is from a future UTC day")
        # An older day is not silently reset by load.  The accounting owner must
        # explicitly invoke rollover and durably save the transition.
        return value

    def save(self, value: RestoredRiskState, *, allow_non_positive_equity: bool = False) -> None:
        self._require_accountable(value, allow_non_positive_equity)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        payload = {"schema": self.SCHEMA, **value.to_dict()}
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as stream:
                json.dump(payload, stream, sort_keys=True, separators=(",", ":"))
                stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary.exists():
                temporary.unlink()

    def rollover(self, value: RestoredRiskState, *, today_utc: date,
                 current_equity: Decimal, allow_non_positive_equity: bool = False) -> RestoredRiskState:
        if today_utc <= value.accounting_day_utc:
            if today_utc < value.accounting_day_utc:
                raise ValueError("UTC accounting day cannot move backwards")
            return value
        equity = current_equity if isinstance(current_equity, Decimal) else Decimal(str(current_equity))
        # Preserve the historical peak; only daily realized PnL rolls at a
        # deliberate UTC day transition.
        rolled = RestoredRiskState(today_utc, Decimal("0"), max(value.peak_equity, equity),
                                   equity, value.policy_version, value.depleted)
        if allow_non_positive_equity:
            self.save(rolled, allow_non_positive_equity=True)
        else:
            self.save(rolled)   # the cash book's call, exactly as it always was
        return rolled
