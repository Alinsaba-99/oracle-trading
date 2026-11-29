"""Passive read models for the oracle-intel control plane."""

from __future__ import annotations

import json
import pathlib
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any


class IntelReadService:
    """Read QuestDB, NATS monitoring and shadow JSONL without side effects."""

    def __init__(
        self,
        *,
        questdb_url: str = "http://127.0.0.1:9000",
        nats_monitor_url: str = "http://127.0.0.1:8222",
        shadow_log_path: str | pathlib.Path = "logs/intel_shadow/decisions.jsonl",
        runner_state_path: str | pathlib.Path = "../oracle-intel/.ig0/live/runner-state.json",
        autopilot_status_path: str | pathlib.Path = "docs/ORACLE_AUTOPILOT_STATUS.md",
        timeout_s: float = 2.0,
    ) -> None:
        self.questdb_url = questdb_url.rstrip("/")
        self.nats_monitor_url = nats_monitor_url.rstrip("/")
        self.shadow_log_path = pathlib.Path(shadow_log_path)
        self.runner_state_path = pathlib.Path(runner_state_path)
        self.autopilot_status_path = pathlib.Path(autopilot_status_path)
        self.timeout_s = timeout_s

    def _http_json(self, url: str) -> tuple[dict[str, Any] | None, str | None]:
        try:
            with urllib.request.urlopen(url, timeout=self.timeout_s) as response:
                value = json.loads(response.read().decode("utf-8"))
            return value if isinstance(value, dict) else None, None
        except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
            return None, str(exc)

    def quest(self, query: str) -> tuple[list[dict[str, Any]], str | None]:
        url = f"{self.questdb_url}/exec?{urllib.parse.urlencode({'query': query})}"
        document, error = self._http_json(url)
        if error or document is None:
            return [], error or "invalid QuestDB response"
        columns = [item["name"] for item in document.get("columns", [])]
        return [dict(zip(columns, row, strict=False)) for row in document.get("dataset", [])], None

    def _decisions(self) -> list[dict[str, Any]]:
        if not self.shadow_log_path.is_file():
            return []
        decisions: list[dict[str, Any]] = []
        for line in self.shadow_log_path.read_text(encoding="utf-8").splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                decisions.append(value)
        return decisions

    def health(self) -> dict[str, Any]:
        jsz, nats_error = self._http_json(f"{self.nats_monitor_url}/jsz")
        raw, quest_error = self.quest("SELECT count() AS count FROM intel_raw_events")
        signals, signals_error = self.quest("SELECT count() AS count FROM intel_signals")
        triage, triage_error = self.quest("SELECT count() AS count FROM intel_triage_results")
        runner: dict[str, Any] | None = None
        runner_error: str | None = None
        try:
            runner = json.loads(self.runner_state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            runner_error = str(exc)
        decisions = self._decisions()
        latest_shadow_ns = max(
            (int(item.get("ts_received_ns", 0)) for item in decisions), default=None
        )
        components = {
            "nats_monitor": "ok" if jsz is not None else "unreachable",
            "questdb_raw": "ok" if quest_error is None else "unreachable",
            "questdb_signals": "ok" if signals_error is None else "unreachable",
            "questdb_triage": "ok" if triage_error is None else "unreachable",
            "runner_state": "ok" if runner is not None else "unreachable",
            "shadow_log": "ok" if self.shadow_log_path.is_file() else "unreachable",
        }
        return {
            "status": "ok" if all(value == "ok" for value in components.values()) else "degraded",
            "components": components,
            "nats": {
                "streams": jsz.get("streams") if jsz else None,
                "consumers": jsz.get("consumers") if jsz else None,
                "messages": jsz.get("messages") if jsz else None,
            },
            "questdb": {
                "raw_events": raw[0].get("count", 0) if raw else None,
                "signals": signals[0].get("count", 0) if signals else None,
                "triage_results": triage[0].get("count", 0) if triage else None,
            },
            "runner_state": runner,
            "shadow_log": {
                "path": str(self.shadow_log_path),
                "decisions": len(decisions),
                "latest_ts_received_ns": latest_shadow_ns,
            },
            "collector_health": {
                "available": quest_error is None,
                "source_count": len((runner or {}).get("sources", [])) if runner else None,
            },
            "errors": {
                "nats": nats_error,
                "questdb_signals": signals_error,
                "questdb_triage": triage_error,
                "runner_state": runner_error,
            },
        }

    def funnel(self, window: str = "24h") -> dict[str, Any]:
        seconds = {"1h": 3600, "24h": 86400, "7d": 7 * 86400}.get(window, 86400)
        since = int((datetime.now(UTC) - timedelta(seconds=seconds)).timestamp() * 1_000_000_000)
        rows, error = self.quest(
            "SELECT source_id, decision, count() AS count FROM intel_triage_results "
            f"WHERE ts_triaged_ns >= {since} GROUP BY source_id, decision"
        )
        decisions = self._decisions()
        counts = Counter(item.get("decision", "UNKNOWN") for item in decisions)
        return {
            "window": window if window in {"1h", "24h", "7d"} else "24h",
            "questdb": rows,
            "post_dedup": dict(sorted(counts.items())),
            "attention": [
                name for name in ("NO_ENTITY", "REJECTED_FAKE", "ARCHIVED_ONLY") if counts[name]
            ],
            "error": error,
        }

    def signals(self, limit: int = 50) -> dict[str, Any]:
        limit = max(1, min(limit, 200))
        rows, error = self.quest(
            "SELECT signal_id, cluster_id, event_type, verify_state, verify_score, "
            "source_credibility, novelty_score, direction, asset_count, ts_published_ns "
            f"FROM intel_signals ORDER BY ts_published_ns DESC LIMIT {limit}"
        )
        assets, asset_error = self.quest(
            "SELECT signal_id, ticker, venue_track, session_state, expected_sign, "
            "edge_weight, executable "
            f"FROM intel_signal_assets ORDER BY signal_id LIMIT {limit * 64}"
        )
        grouped: dict[str, list[dict[str, Any]]] = {}
        for asset in assets:
            grouped.setdefault(str(asset.get("signal_id")), []).append(asset)
        for row in rows:
            row["assets"] = grouped.get(str(row.get("signal_id")), [])
            row["quote_synthetic"] = any(
                item.get("quote_synthetic") is True
                for item in self._decisions()
                if item.get("signal_id") == row.get("signal_id")
            )
        return {"limit": limit, "items": rows, "error": error or asset_error}

    def markout(self) -> dict[str, Any]:
        path = self.shadow_log_path.parent / "markout-report.json"
        status_path = pathlib.Path("docs/ORACLE_AUTOPILOT_STATUS.md")
        gates: dict[str, str] = {}
        if status_path.is_file():
            import re

            for match in re.finditer(
                r"\|\s*(G[0-9]+)[^|]*\|\s*([^|]+)", status_path.read_text(encoding="utf-8")
            ):
                gates[match.group(1)] = " ".join(match.group(2).split())
        if not path.is_file():
            return {"status": "unavailable", "path": str(path), "summary": {}, "gates": gates}
        try:
            return {
                "status": "ok",
                "path": str(path),
                "report": json.loads(path.read_text()),
                "gates": gates,
            }
        except (OSError, json.JSONDecodeError) as exc:
            return {"status": "degraded", "path": str(path), "error": str(exc), "gates": gates}
