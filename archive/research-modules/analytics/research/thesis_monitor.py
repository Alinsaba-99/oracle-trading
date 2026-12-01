"""Lane B monitoring views over the registry; never qualified alpha evidence."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from hashlib import sha256
from statistics import mean
from typing import Any
from uuid import uuid4

from analytics.research.registry import DEFAULT_REGISTRY, ResearchArtifactRegistry

_EXIT_REASONS = ("target_hit", "stop_hit", "time_stop", "invalidation", "manual_close")


class TrialLedger:
    """Monitor turnaround hypotheses separately from qualified trial families."""

    def __init__(self, db_path: str = str(DEFAULT_REGISTRY)) -> None:
        self._registry = ResearchArtifactRegistry(db_path)

    def __enter__(self) -> TrialLedger:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        """Connections are already closed per operation."""

    def register_thesis(
        self,
        *,
        thesis_id: str,
        ticker: str,
        entry_target: float,
        stop_target: float,
        target_price: float,
        position_pct: float,
        catalyst: str,
        invalidation: str,
        horizon_days: int,
        f_score: int | None = None,
        magic_rank: int | None = None,
        return_12m: float | None = None,
        notes: str = "",
    ) -> str:
        if not 0 < position_pct <= 0.05:
            raise ValueError("position_pct out of Lane B range (0, 5%]")
        if not 0 < stop_target < entry_target:
            raise ValueError("stop_target must be positive and below entry_target")
        if not target_price > entry_target:
            raise ValueError("target_price must be above entry_target")
        if horizon_days <= 0:
            raise ValueError("horizon_days must be > 0")
        stamp = datetime.now(UTC).isoformat()
        data = {
            "thesis_id": thesis_id,
            "ticker": ticker,
            "entry_target": entry_target,
            "stop_target": stop_target,
            "target_price": target_price,
            "position_pct": position_pct,
            "catalyst": catalyst,
            "invalidation": invalidation,
            "horizon_days": horizon_days,
            "f_score": f_score,
            "magic_rank": magic_rank,
            "return_12m": return_12m,
            "notes": notes,
            "registered_at": stamp,
        }
        raw = json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":"))
        digest = sha256(raw.encode()).hexdigest()
        self._registry.append_record(
            "thesis", thesis_id, recorded_at=stamp, payload={**data, "pre_hash": digest}
        )
        return digest

    def record_outcome(
        self,
        *,
        thesis_id: str,
        exit_reason: str,
        entry_actual: float | None = None,
        exit_actual: float | None = None,
        pnl_pct: float | None = None,
        pnl_amount: float | None = None,
        bars_held: int | None = None,
        notes: str = "",
    ) -> None:
        if exit_reason not in _EXIT_REASONS:
            raise ValueError("Invalid exit_reason")
        if not self._registry.records("thesis", record_id=thesis_id):
            raise ValueError("thesis_id not registered")
        stamp = datetime.now(UTC).isoformat()
        self._registry.append_record(
            "outcome",
            str(uuid4()),
            parent_id=thesis_id,
            recorded_at=stamp,
            payload={
                "thesis_id": thesis_id,
                "closed_at": stamp,
                "exit_reason": exit_reason,
                "entry_actual": entry_actual,
                "exit_actual": exit_actual,
                "pnl_pct": pnl_pct,
                "pnl_amount": pnl_amount,
                "bars_held": bars_held,
                "notes": notes,
            },
        )

    def list_theses(self, ticker: str | None = None) -> list[dict[str, Any]]:
        records = [json.loads(r.payload_json) for r in reversed(self._registry.records("thesis"))]
        return [r for r in records if ticker is None or r["ticker"] == ticker]

    def list_outcomes(self, thesis_id: str | None = None) -> list[dict[str, Any]]:
        return [
            json.loads(r.payload_json)
            for r in reversed(self._registry.records("outcome"))
            if thesis_id is None or r.parent_id == thesis_id
        ]

    def hit_rate(self) -> dict[str, float | int | None]:
        outcomes = self.list_outcomes()
        hits = Counter(row["exit_reason"] for row in outcomes)
        pnl = [row["pnl_pct"] for row in outcomes if row["pnl_pct"] is not None]
        return {
            "n_theses": len(self.list_theses()),
            "n_with_outcome": len(outcomes),
            **{f"n_{reason}": hits[reason] for reason in _EXIT_REASONS},
            "hit_rate": hits["target_hit"] / len(outcomes) if outcomes else None,
            "avg_pnl_pct": mean(pnl) if pnl else None,
        }

    def export_for_audit(self) -> dict[str, Any]:
        return {
            "theses": self.list_theses(),
            "outcomes": self.list_outcomes(),
            "hit_rate": self.hit_rate(),
        }
