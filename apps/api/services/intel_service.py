"""Passive Intel control plane; PostgreSQL alone supplies shadow observations."""

from __future__ import annotations

import asyncio
import json
import pathlib
import re
import urllib.parse
import urllib.request
from dataclasses import asdict
from http.client import HTTPException
from time import time_ns
from typing import Any

from intel_bridge.markout import DEFAULT_REPORT_PATH, SURVIVORSHIP_BIAS_STATUS
from intel_bridge.reader import (
    DECISION_COLUMNS,
    ReaderUnavailableError,
    decode_decision_row,
    reader_connection,
)

_NS_PER_SECOND = 1_000_000_000
_WINDOWS_S = {"1h": 3600, "24h": 86400, "7d": 7 * 86400}
_STALE_AFTER_S = 6 * 3600  # Same freshness threshold as the observation watchdog.
_SHADOW_ERROR = "Intel PostgreSQL read unavailable"
_SOURCE = "postgresql"
_VIEW_ERRORS = (
    ReaderUnavailableError,
    KeyError,
    ValueError,
    TypeError,
    RecursionError,
    OverflowError,
)

# Freshness excludes revisions/decisions that cannot refresh the observer's watchdog.
_DECISION_HEALTH_SQL = """
SELECT count(*) AS decisions, max(ts_received_ns) AS latest_ts_received_ns,
       max(decision_time_ns) AS latest_decision_time_ns,
       max(ts_received_ns) FILTER (WHERE action IN (
           'ACCEPTED_ENTRY', 'TREATED_AS_UPDATE', 'DEFERRED_QUOTE',
           'REJECTED_CONFLUENCE', 'IGNORED_DOMAIN'
       )) AS latest_current_ts_received_ns
FROM intel_shadow.decisions
"""
# The arrival metrics above include audit dispositions. Report a current
# decision identity, not a late audit row or a lower revision whose receipt
# time happens to be newer (e.g. two consumers racing for the same id).
_LATEST_DECISION_SQL = """
SELECT d.signal_id::text AS signal_id, d.revision FROM intel_shadow.decisions AS d
WHERE d.action <> 'IGNORED_STALE_REVISION'
  AND NOT EXISTS (
      SELECT 1 FROM intel_shadow.decisions AS newer
      WHERE newer.signal_id = d.signal_id AND newer.revision > d.revision
  )
ORDER BY d.ts_received_ns DESC, d.signal_id, d.revision DESC LIMIT 1
"""
_QUARANTINE_HEALTH_SQL = """
SELECT count(*) AS count, max(ts_received_ns) AS latest_ts_received_ns
FROM intel_shadow.quarantine
"""
_FUNNEL_SQL = """
SELECT action, count(*) AS count FROM intel_shadow.decisions
WHERE ts_received_ns BETWEEN $1 AND $2 GROUP BY action ORDER BY action
"""
_QUARANTINE_WINDOW_SQL = """
SELECT count(*) FROM intel_shadow.quarantine WHERE ts_received_ns BETWEEN $1 AND $2
"""
_SIGNALS_SQL = f"""
SELECT {DECISION_COLUMNS}
FROM intel_shadow.decisions AS d
ORDER BY ts_received_ns DESC, d.signal_id, revision DESC LIMIT $1
"""


def _age_s(now_ns: int, stamp_ns: int | None) -> float | None:
    if stamp_ns is None or stamp_ns > now_ns:
        return None
    return (now_ns - stamp_ns) / _NS_PER_SECOND


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _signal_item(row: dict[str, Any]) -> dict[str, Any]:
    stored = decode_decision_row(row)
    signal = stored.signal
    return {
        "signal_id": signal.signal_id,
        "revision": signal.revision,
        "ts_event_ns": signal.ts_event_ns,
        "ts_ingest_ns": signal.ts_ingest_ns,
        "ts_triaged_ns": signal.ts_triaged_ns,
        "ts_published_ns": signal.ts_published_ns,
        "ts_received_ns": stored.ts_received_ns,
        "decision_time_ns": stored.decision_time_ns,
        "expires_at_ns": signal.expires_at_ns,
        "action": stored.action.value,
        "confluence_status": stored.confluence_status.value,
        "confidence": stored.confidence,
        "advisory_multiplier": stored.advisory_multiplier,
        "quote_synthetic": stored.quote_synthetic,
        "cluster_id": signal.cluster_id,
        "lane": signal.lane,
        "vertical": signal.vertical,
        "event_type": signal.event_type,
        "verify_state": signal.verify_state,
        "verify_score": signal.verify_score,
        "source_credibility": signal.source_credibility,
        "novelty_score": signal.novelty_score,
        "direction": signal.direction,
        "reasons": list(stored.reasons),
        "decision_assets": [asdict(asset) for asset in stored.assets],
        "asset_count": len(signal.assets),
        "assets": [
            {
                "signal_id": signal.signal_id,
                "ticker": asset.ticker,
                "venue_track": asset.venue_track,
                "session_state": asset.quote.session_state,
                "expected_sign": asset.expected_sign,
                "edge_weight": asset.edge_weight,
                "executable": asset.quote.executable,
                "quote_ts_ns": asset.quote.quote_ts_ns,
            }
            for asset in signal.assets
        ],
    }


class IntelReadService:
    """Read dedicated PostgreSQL snapshots, QuestDB, and NATS HTTP monitoring."""

    def __init__(
        self,
        *,
        paper_read_dsn: str = "",
        questdb_url: str = "http://127.0.0.1:9000",
        nats_monitor_url: str = "http://127.0.0.1:8222",
        runner_state_path: str | pathlib.Path = "../oracle-intel/.ig0/live/runner-state.json",
        markout_report_path: str | pathlib.Path = DEFAULT_REPORT_PATH,
        autopilot_status_path: str | pathlib.Path = "docs/ORACLE_AUTOPILOT_STATUS.md",
        timeout_s: float = 2.0,
    ) -> None:
        self._paper_read_dsn = paper_read_dsn.strip()
        self.questdb_url = questdb_url.rstrip("/")
        self.nats_monitor_url = nats_monitor_url.rstrip("/")
        self.runner_state_path = pathlib.Path(runner_state_path)
        self.markout_report_path = pathlib.Path(markout_report_path)
        self.autopilot_status_path = pathlib.Path(autopilot_status_path)
        self.timeout_s = timeout_s

    def _http_json(self, url: str) -> dict[str, Any] | None:
        try:
            with urllib.request.urlopen(url, timeout=self.timeout_s) as response:
                value = json.loads(response.read())
            return value if isinstance(value, dict) else None
        except (OSError, HTTPException, ValueError, RecursionError):
            return None  # Transport diagnostics can include configured endpoints/credentials.

    def _quest(self, query: str) -> list[dict[str, Any]] | None:
        url = f"{self.questdb_url}/exec?{urllib.parse.urlencode({'query': query})}"
        document = self._http_json(url)
        if document is None or "error" in document:
            return None
        columns = document.get("columns")
        data = document.get("dataset")
        if not isinstance(columns, list) or not isinstance(data, list) or not columns:
            return None
        names: list[str] = []
        for column in columns:
            if not isinstance(column, dict) or not isinstance(name := column.get("name"), str):
                return None
            names.append(name)
        if len(set(names)) != len(names) or any(
            not isinstance(row, list) or len(row) != len(names) for row in data
        ):
            return None
        return [dict(zip(names, row, strict=True)) for row in data]

    def _quest_count(self, table: str) -> int | None:
        rows = self._quest(f"SELECT count() AS count FROM {table}")
        return _count(rows[0].get("count")) if rows and len(rows) == 1 else None

    def _nats_metrics(self) -> dict[str, int | None]:
        jsz = self._http_json(f"{self.nats_monitor_url}/jsz") or {}
        return {key: _count(jsz.get(key)) for key in ("streams", "consumers", "messages")}

    def _runner_state(self) -> dict[str, int | None] | None:
        try:
            state = json.loads(self.runner_state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(state, dict):
            return None
        sources = state.get("sources")
        if isinstance(sources, list):
            return {"source_count": len(sources)}
        if state.get("schema_version") == "intel.runner-state.v1" and isinstance(
            state.get("state"), dict
        ):
            # This producer file persists dedup state, not the configured source population.
            return {"source_count": None}
        return None

    async def _shadow_health(self) -> tuple[dict[str, Any], str, str | None]:
        decisions: dict[str, Any] = dict.fromkeys(
            (
                "decisions",
                "latest_ts_received_ns",
                "latest_decision_time_ns",
                "latest_current_ts_received_ns",
            )
        )
        quarantine: dict[str, Any] = {"count": None, "latest_ts_received_ns": None}
        latest = None
        error = None
        try:
            async with reader_connection(self._paper_read_dsn, timeout_s=self.timeout_s) as conn:
                sums = await conn.fetchrow(_DECISION_HEALTH_SQL)
                recent = await conn.fetchrow(_LATEST_DECISION_SQL)
                quarantined = await conn.fetchrow(_QUARANTINE_HEALTH_SQL)
                if sums is None or quarantined is None:
                    raise ReaderUnavailableError(_SHADOW_ERROR)
            decisions.update(dict(sums))
            quarantine.update(dict(quarantined))
            latest = recent
        except ReaderUnavailableError:
            error = _SHADOW_ERROR

        as_of_ns = time_ns()
        current_ns = decisions["latest_current_ts_received_ns"]
        current_age_s = _age_s(as_of_ns, current_ns)
        quarantine["age_s"] = _age_s(as_of_ns, quarantine["latest_ts_received_ns"])
        if error:
            feed_status = "unavailable"
        elif any(
            stamp is not None and stamp > as_of_ns
            for stamp in (
                decisions["latest_ts_received_ns"],
                decisions["latest_decision_time_ns"],
                quarantine["latest_ts_received_ns"],
            )
        ):
            feed_status = "clock_skew"
        elif quarantine["latest_ts_received_ns"] is not None and (
            current_ns is None or quarantine["latest_ts_received_ns"] >= current_ns
        ):
            feed_status = "quarantined"
        elif current_age_s is None:
            feed_status = "no_current_signal"
        elif current_age_s >= _STALE_AFTER_S:
            feed_status = "stale"
        else:
            feed_status = "ok"
        return (
            {
                **decisions,
                "source": _SOURCE,
                "as_of_ns": as_of_ns,
                "latest_signal_id": latest["signal_id"] if latest is not None else None,
                "latest_revision": latest["revision"] if latest is not None else None,
                "latest_age_s": _age_s(as_of_ns, decisions["latest_ts_received_ns"]),
                "latest_current_age_s": current_age_s,
                "stale_after_s": _STALE_AFTER_S,
                "quarantine": quarantine,
            },
            feed_status,
            error,
        )

    async def health(self) -> dict[str, Any]:
        nats, raw, signals, triage, runner, shadow = await asyncio.gather(
            asyncio.to_thread(self._nats_metrics),
            asyncio.to_thread(self._quest_count, "intel_raw_events"),
            asyncio.to_thread(self._quest_count, "intel_signals"),
            asyncio.to_thread(self._quest_count, "intel_triage_results"),
            asyncio.to_thread(self._runner_state),
            self._shadow_health(),
        )
        shadow_metrics, feed_status, shadow_error = shadow
        errors = {
            "nats_monitor": "NATS monitoring unavailable" if None in nats.values() else None,
            "questdb_raw": "QuestDB raw count unavailable" if raw is None else None,
            "questdb_signals": "QuestDB signal count unavailable" if signals is None else None,
            "questdb_triage": "QuestDB triage count unavailable" if triage is None else None,
            "runner_state": "Runner state unavailable" if runner is None else None,
            "intel_shadow": shadow_error,
        }
        components = {name: "unreachable" if error else "ok" for name, error in errors.items()}
        components["shadow_feed"] = feed_status
        return {
            "status": "ok" if all(value == "ok" for value in components.values()) else "degraded",
            "components": components,
            "nats": nats,
            "questdb": {"raw_events": raw, "signals": signals, "triage_results": triage},
            "runner_state": runner,
            "intel_shadow": shadow_metrics,
            "collector_health": {
                "available": raw is not None,
                "source_count": runner["source_count"] if runner is not None else None,
            },
            "errors": errors,
        }

    def _quest_funnel(self, since_ns: int, as_of_ns: int) -> list[dict[str, Any]] | None:
        rows = self._quest(
            "SELECT source_id, decision, count() AS count FROM intel_triage_results "
            f"WHERE ts_triaged_ns >= {since_ns} AND ts_triaged_ns <= {as_of_ns} "
            "GROUP BY source_id, decision"
        )
        if rows is None or any(
            not isinstance(row.get("source_id"), str)
            or not isinstance(row.get("decision"), str)
            or _count(row.get("count")) is None
            for row in rows
        ):
            return None
        return rows

    async def _shadow_funnel(
        self, since_ns: int, as_of_ns: int
    ) -> tuple[dict[str, int] | None, int | None]:
        try:
            async with reader_connection(self._paper_read_dsn, timeout_s=self.timeout_s) as conn:
                rows = await conn.fetch(_FUNNEL_SQL, since_ns, as_of_ns)
                count = await conn.fetchval(_QUARANTINE_WINDOW_SQL, since_ns, as_of_ns)
            return {row["action"]: row["count"] for row in rows}, count
        except ReaderUnavailableError:
            return None, None

    async def funnel(self, window: str = "24h") -> dict[str, Any]:
        window = window if window in _WINDOWS_S else "24h"
        as_of_ns = time_ns()
        since_ns = as_of_ns - _WINDOWS_S[window] * _NS_PER_SECOND
        rows, (counts, quarantine_count) = await asyncio.gather(
            asyncio.to_thread(self._quest_funnel, since_ns, as_of_ns),
            self._shadow_funnel(since_ns, as_of_ns),
        )
        producer_attention = {row["decision"] for row in rows or [] if row["count"] > 0}
        attention = [
            name
            for name in ("NO_ENTITY", "REJECTED_FAKE", "ARCHIVED_ONLY")
            if name in producer_attention
        ]
        if quarantine_count:
            attention.append("QUARANTINE")
        errors = {
            "questdb": "QuestDB triage funnel unavailable" if rows is None else None,
            "intel_shadow": _SHADOW_ERROR if counts is None else None,
        }
        error = errors["intel_shadow"] or errors["questdb"]
        return {
            "status": "degraded" if error else "ok",
            "window": window,
            "since_ns": since_ns,
            "as_of_ns": as_of_ns,
            "source": _SOURCE,
            "questdb": rows,
            "post_dedup": counts,
            "quarantine_count": quarantine_count,
            "attention": attention if attention or error is None else None,
            "error": error,
            "errors": errors,
        }

    async def signals(self, limit: int = 50) -> dict[str, Any]:
        limit = max(1, min(limit, 200))
        try:
            async with reader_connection(self._paper_read_dsn, timeout_s=self.timeout_s) as conn:
                rows = await conn.fetch(_SIGNALS_SQL, limit)
            items = [_signal_item(dict(row)) for row in rows]
        except _VIEW_ERRORS:
            return {
                "limit": limit,
                "source": _SOURCE,
                "status": "unavailable",
                "items": [],
                "error": _SHADOW_ERROR,
            }
        return {"limit": limit, "source": _SOURCE, "status": "ok", "items": items, "error": None}

    def markout(self) -> dict[str, Any]:
        """Read a labeled, precomputed report; never infer live state from it."""
        gates: dict[str, str] = {}
        try:
            status = self.autopilot_status_path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            pass
        else:
            for match in re.finditer(r"\|\s*(G[0-9]+)[^|]*\|\s*([^|]+)", status):
                gates[match.group(1)] = " ".join(match.group(2).split())
        result: dict[str, Any] = {"source": "precomputed_report", "gates": gates, "report": None}
        try:
            report = json.loads(self.markout_report_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {**result, "status": "unavailable"}
        except (OSError, ValueError, RecursionError):
            return {**result, "status": "degraded", "error": "Markout report unreadable"}
        if isinstance(report, dict) and isinstance(report.get("summary"), dict):
            if report.get("schema_version") == "intel-markout-v2":
                measurement = report.get("status")
                expected_ok = measurement in ("measured", "study_only")
                scope = report.get("scope")
                total = _count(report.get("total_measured"))
                if measurement in ("measured", "study_only", "unmeasured") and (
                    report.get("ok") is expected_ok
                ):
                    if "total_measured" not in report or (
                        isinstance(scope, dict) and scope.get("received_scope") == "unknown_legacy"
                    ):
                        return {**result, "status": "historical", "report": report}
                    study, executable = report.get("study"), report.get("executable")
                    if isinstance(study, dict) and isinstance(executable, dict):
                        a = _count(study.get("measured_rows"))
                        b = _count(executable.get("measured_rows"))
                        if (
                            a is not None
                            and b is not None
                            and total == a + b
                            and measurement
                            == ("measured" if b else "study_only" if a else "unmeasured")
                            and isinstance(report.get("absence_reasons"), dict)
                            and report.get("survivorship_bias_status") == SURVIVORSHIP_BIAS_STATUS
                        ):
                            status = "ok" if measurement == "measured" else measurement
                            return {**result, "status": status, "report": report}
            elif "schema_version" not in report and report.get("ok") is True:
                return {**result, "status": "historical", "report": report}
        return {**result, "status": "degraded", "error": "Invalid markout report"}
