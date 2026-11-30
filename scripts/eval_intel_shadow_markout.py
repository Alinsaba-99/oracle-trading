"""Generate the read-only Intel markout report; no producer or broker connections.

The default cohort is the PostgreSQL decision table, read using only
ORACLE_PAPER_READ_DSN. Supply independent price observations with
--prices-parquet. The old OHLCV and --shadow-log inputs are diagnostic only:
legacy bar labels do not establish effective time or bar provenance, and a
legacy decision line is not a complete ShockSignal or a durable gate decision.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from collections.abc import Iterable, Mapping
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal, TypedDict
from uuid import UUID

import msgspec
from intel_contracts.vocab import TICKER_PATTERN, VENUE_TRACKS

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config.storage import PostgresDsn, find_dsn  # noqa: E402
from intel_bridge import reader  # noqa: E402
from intel_bridge.gate import AdvisoryAction  # noqa: E402
from intel_bridge.markout import (  # noqa: E402
    DEFAULT_REPORT_PATH,
    AssetKey,
    MarkoutDecision,
    MarkoutPolicy,
    MarkoutReport,
    PricePoint,
    SignalIdentity,
    evaluate_markouts,
)

_MAX_BIGINT = 2**63 - 1
_LEGACY_RESOLUTIONS = ("1m", "5m", "15m", "1h", "4h", "1d")
_DECISIONS_SQL = f"""
SELECT {reader.DECISION_COLUMNS}
FROM intel_shadow.decisions
WHERE ($1::bigint IS NULL OR ts_received_ns >= $1)
  AND ($2::bigint IS NULL OR ts_received_ns <= $2)
ORDER BY signal_id, revision
"""
_QUARANTINE_SQL = """
SELECT reason, count(*) AS n FROM intel_shadow.quarantine
WHERE ($1::bigint IS NULL OR ts_received_ns >= $1)
  AND ($2::bigint IS NULL OR ts_received_ns <= $2)
GROUP BY reason ORDER BY reason
"""


class InputReport(TypedDict):
    decision_source: Literal["postgresql", "untrusted_legacy_jsonl"]
    receipt_since_ns: int | None
    receipt_through_ns: int | None
    price_source: Literal["independent_price_parquet", "legacy_ohlcv_labels"]
    invalid_legacy_lines: int | None
    repeated_legacy_identities: int | None
    duplicate_deliveries: None  # Not recorded by the decision table.
    quarantine_records_by_reason: dict[str, int] | None  # Not a population of signal IDs.


class RenderedMarkoutReport(MarkoutReport):
    input: InputReport


def decode_persisted_decision(row: Mapping[str, object]) -> MarkoutDecision:
    """Use the exact wire signal and the separately stored gate view, never re-gate."""
    stored = reader.decode_decision_row(row)
    signal = stored.signal
    return MarkoutDecision(
        signal_id=signal.signal_id,
        revision=signal.revision,
        action=stored.action,
        signal=signal,
        ts_received_ns=stored.ts_received_ns,
        decision_time_ns=stored.decision_time_ns,
        quote_synthetic=stored.quote_synthetic,
        gate_assets=stored.assets,
        persisted=True,
        raw_sha256=stored.raw_sha256,
        confidence=stored.confidence,
        confluence_status=stored.confluence_status,
        reasons=stored.reasons,
    )


async def load_persisted_decisions(
    *, since_ns: int | None, as_of_ns: int | None
) -> tuple[list[MarkoutDecision], dict[str, int]]:
    async with reader.reader_connection(find_dsn(PostgresDsn.PAPER_READER)) as conn:
        rows = await conn.fetch(_DECISIONS_SQL, since_ns, as_of_ns)
        quarantine = await conn.fetch(_QUARANTINE_SQL, since_ns, as_of_ns)
    try:
        return (
            [decode_persisted_decision(dict(row)) for row in rows],
            {row["reason"]: row["n"] for row in quarantine},
        )
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise reader.ReaderUnavailableError("Invalid persisted Intel decision evidence") from None


def _nonnegative_ns(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= _MAX_BIGINT else None


def _legacy_decision(document: object) -> MarkoutDecision:
    if not isinstance(document, dict) or not isinstance(sig_id := document.get("signal_id"), str):
        raise ValueError("Not a legacy decision")
    if str(UUID(sig_id)) != sig_id:
        raise ValueError("Not a normalized signal identity")
    action = None
    if isinstance(value := document.get("decision"), str):
        with suppress(ValueError):
            action = AdvisoryAction(value)
    revision = _nonnegative_ns(document.get("revision")) or None
    synthetic = document.get("quote_synthetic")
    assets: set[AssetKey] = set()
    if isinstance(views := document.get("executables"), list):
        for view in views:
            if not isinstance(view, dict):
                continue
            ticker, track = view.get("ticker"), view.get("venue_track")
            if not isinstance(ticker, str) or not TICKER_PATTERN.fullmatch(ticker):
                continue
            hop = view.get("hop")
            assets.add(
                AssetKey(
                    ticker,
                    track if isinstance(track, str) and track in VENUE_TRACKS else None,
                    hop if type(hop) is int and 0 <= hop <= 2 else None,
                )
            )
    return MarkoutDecision(
        sig_id,
        revision,
        action,
        ts_published_ns=_nonnegative_ns(document.get("ts_published_ns")),
        quote_synthetic=synthetic if type(synthetic) is bool else None,
        legacy_assets=tuple(sorted(assets, key=str)),
        input_reason="untrusted_legacy_projection",
    )


def load_legacy_decisions(path: Path) -> tuple[list[MarkoutDecision], int, int]:
    decisions: dict[SignalIdentity, MarkoutDecision] = {}
    invalid = repeated = 0
    with path.open("rb") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                decision = _legacy_decision(json.loads(line))
            except (ValueError, RecursionError):
                invalid += 1
                continue
            if decision.identity in decisions:
                repeated += 1
            else:
                decisions[decision.identity] = decision
    return list(decisions.values()), invalid, repeated


def load_price_points(path: Path, tickers: set[str]) -> list[PricePoint]:
    """Read local typed observations; filenames and old Date columns are not clocks."""
    from pyarrow.parquet import ParquetFile

    points: list[PricePoint] = []
    with path.open("rb") as handle:
        parquet = ParquetFile(handle)
        if not {"ticker", "ts_ns", "price"} <= set(parquet.schema_arrow.names):
            raise ValueError("Independent prices require ticker, ts_ns, and price columns")
        for batch in parquet.iter_batches():
            for row in batch.to_pylist():
                ticker = row["ticker"]
                if isinstance(ticker, str) and ticker in tickers:
                    points.append(msgspec.convert(row, type=PricePoint, strict=True))
    return points


def load_legacy_ohlcv(ohlcv_dir: Path, tickers: Iterable[str]) -> list[PricePoint]:
    """Keep at most one unclocked diagnostic observation per matched legacy ticker."""
    points: list[PricePoint] = []
    for ticker in sorted(tickers):
        stem = ticker.replace("-", "_")
        for resolution in _LEGACY_RESOLUTIONS:
            path = ohlcv_dir / f"{stem}_{resolution}.parquet"
            if not path.is_file():
                continue
            from pyarrow.parquet import ParquetFile

            with path.open("rb") as handle:
                for batch in ParquetFile(handle).iter_batches(columns=["Close"]):
                    price = (
                        next(
                            (
                                value
                                for value in batch.column(0).to_pylist()
                                if type(value) in (float, int)
                                and math.isfinite(value)
                                and value > 0
                            ),
                            None,
                        )
                        if batch.num_columns
                        else None
                    )
                    if price is not None:
                        points.append(PricePoint(ticker, None, float(price)))
                        break
                else:
                    continue
            break
    return points


def _ns_arg(value: str) -> int:
    ns = _nonnegative_ns(int(value))
    if ns is None:
        raise argparse.ArgumentTypeError("expected nonnegative epoch ns in PostgreSQL BIGINT range")
    return ns


def _write_report(path: Path, contents: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(contents)
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since-ns", type=_ns_arg, help="inclusive durable receipt lower bound")
    parser.add_argument("--as-of-ns", type=_ns_arg, help="inclusive receipt and price cutoff")
    parser.add_argument(
        "--shadow-log", type=Path, help="untrusted legacy JSONL instead of PostgreSQL"
    )
    price_input = parser.add_mutually_exclusive_group()
    price_input.add_argument("--prices-parquet", type=Path, help="typed independent observations")
    price_input.add_argument(
        "--ohlcv-dir", type=Path, default=Path("data/ohlcv"), help="legacy only"
    )
    parser.add_argument(
        "--report", default=DEFAULT_REPORT_PATH, help="output file; '-' is stdout only"
    )
    args = parser.parse_args(argv)
    if args.since_ns is not None and args.as_of_ns is not None and args.since_ns > args.as_of_ns:
        parser.error("--since-ns must not follow --as-of-ns")
    if args.shadow_log is not None and args.since_ns is not None:
        parser.error("a durable receipt window cannot be applied to legacy JSONL")
    report_path = None if args.report == "-" else Path(args.report)
    if report_path is not None and any(
        report_path.resolve() == path.resolve()
        for path in (args.shadow_log, args.prices_parquet)
        if path is not None
    ):
        parser.error("the report cannot overwrite an input")

    durable = args.shadow_log is None
    quarantine = invalid = repeated = None
    try:
        if durable:
            decisions, quarantine = asyncio.run(
                load_persisted_decisions(since_ns=args.since_ns, as_of_ns=args.as_of_ns)
            )
        else:
            decisions, invalid, repeated = load_legacy_decisions(args.shadow_log)
    except reader.ReaderUnavailableError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError):
        print("Intel legacy decisions unavailable", file=sys.stderr)
        return 2

    tickers = {asset.ticker for decision in decisions for asset in decision.assets}
    if (
        report_path is not None
        and args.prices_parquet is None
        and any(
            report_path.resolve()
            == (args.ohlcv_dir / f"{ticker.replace('-', '_')}_{resolution}.parquet").resolve()
            for ticker in tickers
            for resolution in _LEGACY_RESOLUTIONS
        )
    ):
        parser.error("the report cannot overwrite a legacy price input")
    try:
        prices = (
            load_price_points(args.prices_parquet, tickers)
            if args.prices_parquet is not None
            else load_legacy_ohlcv(args.ohlcv_dir, tickers)
        )
        policy = MarkoutPolicy(as_of_ns=args.as_of_ns)
        report: RenderedMarkoutReport = {
            **evaluate_markouts(decisions, prices, durable_input=durable, policy=policy),
            "input": {
                "decision_source": "postgresql" if durable else "untrusted_legacy_jsonl",
                "receipt_since_ns": args.since_ns,
                "receipt_through_ns": args.as_of_ns if durable else None,
                "price_source": (
                    "independent_price_parquet" if args.prices_parquet else "legacy_ohlcv_labels"
                ),
                "invalid_legacy_lines": invalid,
                "repeated_legacy_identities": repeated,
                "duplicate_deliveries": None,
                "quarantine_records_by_reason": quarantine,
            },
        }
        rendered = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if report_path is not None:
            _write_report(report_path, rendered)
    except (OSError, ValueError, TypeError, ImportError, OverflowError):
        print("Intel price input or report unavailable", file=sys.stderr)
        return 2
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
