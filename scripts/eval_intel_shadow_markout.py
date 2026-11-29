"""Offline markout evaluation for the intel shadow soak (BL-748).

Reads the append-only JSONL decision log written by
``core.events.intel_shadow_runner`` (one line per post-dedup decision),
loads real PIT prices from the project OHLCV parquet store
(``data/ohlcv/*.parquet``, schema: ``Date TIMESTAMP, Open, High, Low, Close,
Volume``), and measures pre-registered markouts per lane with
``reanchor_t0_from_prices=True`` -- synthetic producer quotes are never
divided into market prices.

Usage (from the repository root)::

    uv run python scripts/eval_intel_shadow_markout.py \
        --shadow-log logs/intel_shadow/decisions.jsonl \
        --ohlcv-dir data/ohlcv \
        --report docs/reports/intel-markout-soak.json

The report is deterministic JSON (sorted keys): the future /intel UI can
render it verbatim, and a re-run over the same inputs must produce the same
bytes.  Exit code 0 with ``{"ok": true, ...}`` even when zero rows are
measured (an empty soak is a valid early report, not a failure).
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.events.intel_markout import PricePoint, compute_markouts, summarize_markouts  # noqa: E402


def load_decisions(path: pathlib.Path) -> list[dict[str, object]]:
    """Parse the shadow JSONL; skip malformed lines with a visible count."""

    decisions: list[dict[str, object]] = []
    skipped = 0
    if not path.is_file():
        return decisions
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            document = json.loads(line)
        except json.JSONDecodeError:
            skipped += 1
            continue
        if isinstance(document, dict):
            decisions.append(document)
    if skipped:
        print(json.dumps({"warn": "malformed shadow lines skipped", "count": skipped}))
    return decisions


def load_price_points(
    ohlcv_dir: pathlib.Path, tickers: set[str], *, min_ts_ns: int, max_ts_ns: int
) -> list[PricePoint]:
    """Map ticker -> parquet rows -> PricePoint list (ns epoch, Close).

    Ticker conventions: ``<SYM>_<tf>.parquet`` with uppercase symbols and
    underscores (e.g. ``ES_1d.parquet``, ``BTC_USDT_1h.parquet``).  The
    closest filename prefix wins: the 1h file is preferred over 1d for
    horizon coverage; missing tickers simply produce no points (their rows
    will report ``measured=False``).
    """

    points: list[PricePoint] = []
    if not ohlcv_dir.is_dir():
        return points
    for ticker in sorted(tickers):
        needle = ticker.upper().replace("-", "_")
        candidates = sorted(
            path
            for path in ohlcv_dir.glob(f"{needle}_*.parquet")
            if path.stem.split("_", 1)[1] in {"1m", "5m", "15m", "1h", "4h", "1d"}
        )
        # prefer the finest timeframe that exists for horizon coverage
        order = {"1m": 0, "5m": 1, "15m": 2, "1h": 3, "4h": 4, "1d": 5}
        candidates.sort(key=lambda path: order.get(path.stem.split("_", 1)[1], 9))
        if not candidates:
            continue
        path = candidates[0]
        rows = _read_parquet(path)
        for ts_ns, price in rows:
            if min_ts_ns <= ts_ns <= max_ts_ns:
                points.append(PricePoint(ticker=ticker, price=price, ts_ns=ts_ns))
    return points


def _read_parquet(path: pathlib.Path) -> list[tuple[int, float]]:
    """Read (ts_ns, Close) pairs; avoids importing duckdb unless present."""

    import duckdb  # local: the eval is still importable without duckdb

    connection = duckdb.connect()
    try:
        relation = connection.execute(
            f"SELECT Date, Close FROM read_parquet('{path}') ORDER BY Date"
        ).fetchall()
    finally:
        connection.close()
    pairs: list[tuple[int, float]] = []
    for date_value, close_value in relation:
        if close_value is None or date_value is None:
            continue
        seconds = date_value.timestamp() if hasattr(date_value, "timestamp") else float(date_value)
        pairs.append((int(seconds * 1_000_000_000), float(close_value)))
    return pairs


def evaluate(decisions: list[dict[str, object]], prices: list[PricePoint]) -> dict[str, object]:
    """Rebuild signals from the log payloads and measure markouts.

    The JSONL lines carry the decision, not the full signal payload, so the
    adapter reads the signal-level identity fields it logged (signal_id,
    event_type, verify_state, novelty, ts_published_ns) and the per-asset
    ``executables`` views.  Markouts are computed per logged decision with
    real PIT prices; ``quote_synthetic`` rows are the ones this adapter
    exists for (reanchored t0).
    """

    from core.events.intel_bridge import AdvisoryAsset, AdvisoryQuote, AdvisorySignal

    synthetic = sum(1 for item in decisions if item.get("quote_synthetic") is True)
    rows = []
    measured_signals = 0
    for decision in decisions:
        if decision.get("decision") not in {"ACCEPTED_ENTRY", "TREATED_AS_UPDATE"}:
            continue  # deferred/expired/ignored decisions have no markout lane
        executables = decision.get("executables") or []
        if not executables:
            continue
        published_ns = int(decision["ts_published_ns"])  # type: ignore[arg-type]
        assets = []
        for view in executables:
            quote = AdvisoryQuote(
                ticker=str(view["ticker"]),
                venue_track=str(view["venue_track"]),
                session_state="RTH",
                quote_ts_ns=published_ns,
                bid=float(view["price_t0"]),  # type: ignore[arg-type]
                ask=float(view["price_t0"]),  # type: ignore[arg-type]
                mid=float(view["price_t0"]),  # type: ignore[arg-type]
                spread_bps=0.0,
                staleness_sec=0.0,
                executable=True,
            )
            assets.append(
                AdvisoryAsset(
                    ticker=str(view["ticker"]),
                    venue_track=str(view["venue_track"]),
                    hop=0,
                    expected_sign=1 if float(view["signed_edge"]) >= 0 else -1,
                    edge_weight=abs(float(view["signed_edge"])) or 1.0,
                    quote=quote,
                )
            )
        # Rebuild the minimal signal the harness needs; ids come from the log.
        signal = AdvisorySignal.model_construct(
            schema_version="v1",
            signal_id=str(decision["signal_id"]),
            cluster_id=str(decision["cluster_id"]),
            ts_event_ns=(
                int(decision["ts_event_ns"]) if decision.get("ts_event_ns") is not None else None
            ),
            ts_ingest_ns=published_ns,
            ts_triaged_ns=published_ns,
            ts_published_ns=published_ns,
            lane="L1_STRUCT",
            vertical=str(decision.get("vertical", "UNKNOWN")),
            event_type=str(decision["event_type"]),
            verify_state=str(decision["verify_state"]),
            verify_score=float(decision.get("verify_score", 0.0)),
            source_credibility=float(decision.get("confidence", 0.0)),
            novelty_score=float(decision.get("novelty_score", 0.0)),
            direction=0.0,
            half_life_sec=3600,
            expires_at_ns=published_ns + 3600 * 10**9,
            assets=assets,
            analog_summary=None,
        )
        measured_signals += 1
        rows.extend(
            compute_markouts(
                signal, str(decision["decision"]), prices, reanchor_t0_from_prices=True
            )
        )
    return {
        "ok": True,
        "decisions": len(decisions),
        "measured_signals": measured_signals,
        "quote_synthetic_decisions": synthetic,
        "price_points": len(prices),
        "summary": summarize_markouts(rows),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="eval_intel_shadow_markout",
        description="Pre-registered markout report from the shadow soak JSONL",
    )
    parser.add_argument("--shadow-log", default="logs/intel_shadow/decisions.jsonl")
    parser.add_argument("--ohlcv-dir", default="data/ohlcv")
    parser.add_argument("--report", default=None, help="write the JSON report here")
    args = parser.parse_args(argv)

    decisions = load_decisions(pathlib.Path(args.shadow_log))
    tickers = {
        str(view["ticker"])
        for decision in decisions
        for view in (decision.get("executables") or [])
    }
    stamps = [int(item["ts_published_ns"]) for item in decisions if "ts_published_ns" in item]  # type: ignore[arg-type]
    if stamps:
        margin_ns = 7 * 24 * 3600 * 10**9
        prices = load_price_points(
            pathlib.Path(args.ohlcv_dir),
            tickers,
            min_ts_ns=min(stamps) - margin_ns,
            max_ts_ns=max(stamps) + margin_ns,
        )
    else:
        prices = []
    report = evaluate(decisions, prices)
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.report:
        out = pathlib.Path(args.report)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
