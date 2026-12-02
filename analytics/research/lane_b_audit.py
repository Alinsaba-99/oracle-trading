"""Wave 4B Lane B diagnostic, using only local US SimFin CSVs."""

from __future__ import annotations

import argparse
import hashlib
import json
from bisect import bisect_left
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from itertools import product
from math import isclose, isfinite, sqrt
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from analytics.fundamental.simfin_loader import SimFinLoader
from analytics.metrics.canonical import sharpe_ratio
from analytics.research.factory.ic_screen import block_bootstrap_t
from analytics.strategy import lane_b_backtester
from analytics.strategy.lane_b_backtester import (
    LaneBBacktestConfig,
    LaneBBacktester,
    LaneBBacktestResult,
)

START = datetime(2020, 10, 1)
END = datetime(2025, 8, 14)
WINDOWS = {
    "full": (START, END),
    "train": (START, datetime(2023, 12, 31)),
    "bear_2022": (datetime(2022, 1, 1), datetime(2022, 12, 31)),
    "validation": (datetime(2024, 1, 1), END),
}
REPORT_DIR = Path("docs/reports/lane-b-composite")
REPORT_NAME = "2026-12-02-lane-b-disinfected-audit"
HISTORIC = REPORT_DIR / "2026-09-03-bl726-qualification.json"
SPY_ID = 1072401
PER_YEAR = 252
BASE = LaneBBacktestConfig(
    target_annual_vol=0.40,
    benchmark_simfin_id=SPY_ID,
    cost_bps_per_side=20.0,
    min_price=5.0,
    min_avg_dollar_volume_20d=2_000_000.0,
)
STATEMENT = {"SimFinId": pl.Int64, "Publish Date": pl.Date, "Restated Date": pl.Date}
SCHEMAS = {
    "us-income-quarterly.csv": STATEMENT
    | dict.fromkeys(
        ["Revenue", "Gross Profit", "Operating Income (Loss)", "Net Income"], pl.Float64
    ),
    "us-balance-quarterly.csv": STATEMENT
    | dict.fromkeys(
        [
            "Total Assets",
            "Total Current Assets",
            "Total Current Liabilities",
            "Long Term Debt",
            "Total Equity",
            "Shares (Diluted)",
        ],
        pl.Float64,
    ),
    "us-cashflow-quarterly.csv": STATEMENT | {"Net Cash from Operating Activities": pl.Float64},
    "us-shareprices-daily.csv": {
        "Ticker": pl.String,
        "SimFinId": pl.Int64,
        "Date": pl.Date,
        "Close": pl.Float64,
        "Adj. Close": pl.Float64,
        "Volume": pl.Float64,
    },
    "us-companies.csv": {"SimFinId": pl.Int64, "Company Name": pl.String},
}


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class LocalSimFinCsv(SimFinLoader):
    """Read the fixed CSV set once. Required columns use explicit types."""

    def __init__(self, repo: Path) -> None:
        # The SDK constructor configures disk caches and global SDK state.
        root = repo / "data" / "simfin"
        self.tables = {}
        self.inputs: dict[str, dict[str, str | int]] = {}
        for name, schema in SCHEMAS.items():
            path = root / name
            if path.resolve(strict=True) != path or not path.is_file():
                raise ValueError(f"expected regular local CSV: {path}")
            frame = pl.read_csv(
                path,
                separator=";",
                columns=list(schema),
                schema_overrides=schema,
                infer_schema_length=0,
            )
            self.tables[name] = frame
            self.inputs[name] = {"sha256": _sha256(path), "rows": frame.height}

    def income_statements(self, *, refresh: bool = False) -> pl.DataFrame:
        if refresh:
            raise ValueError("this audit uses a fixed CSV snapshot")
        return self.tables["us-income-quarterly.csv"]

    def balance_sheets(self, *, refresh: bool = False) -> pl.DataFrame:
        if refresh:
            raise ValueError("this audit uses a fixed CSV snapshot")
        return self.tables["us-balance-quarterly.csv"]

    def cash_flows(self, *, refresh: bool = False) -> pl.DataFrame:
        if refresh:
            raise ValueError("this audit uses a fixed CSV snapshot")
        return self.tables["us-cashflow-quarterly.csv"]

    def daily_prices(self, *, refresh: bool = False) -> pl.DataFrame:
        if refresh:
            raise ValueError("this audit uses a fixed CSV snapshot")
        return self.tables["us-shareprices-daily.csv"]

    def companies(self, *, refresh: bool = False) -> pl.DataFrame:
        if refresh:
            raise ValueError("this audit uses a fixed CSV snapshot")
        return self.tables["us-companies.csv"]


def _day(day: datetime) -> str:
    return day.date().isoformat()


def _mean_std(values: list[float]) -> tuple[float | None, float | None]:
    return (
        float(np.mean(values)) if values else None,
        float(np.std(values, ddof=1)) if len(values) > 1 else None,
    )


def _beta_metrics(portfolio: list[float], benchmark: list[float]) -> dict[str, float | None]:
    metrics: dict[str, float | None] = dict.fromkeys(
        ("beta", "annual_alpha", "annual_residual_vol", "residual_ir", "active_ir")
    )
    if len(portfolio) < 3:
        return metrics
    y, x = np.asarray(portfolio), np.asarray(benchmark)
    centered = x - x.mean()
    if (variance := float(centered @ centered)) <= 0.0:
        return metrics
    beta = float(centered @ (y - y.mean())) / variance
    residual = y - beta * x  # Includes the intercept in the mean.
    alpha_daily = float(residual.mean())
    residual_std = float(residual.std(ddof=1))
    active = y - x
    active_std = float(active.std(ddof=1))
    return {
        "beta": beta,
        "annual_alpha": PER_YEAR * alpha_daily,
        "annual_residual_vol": sqrt(PER_YEAR) * residual_std,
        "residual_ir": sqrt(PER_YEAR) * alpha_daily / residual_std
        if residual_std > 1e-12
        else None,
        "active_ir": sqrt(PER_YEAR) * float(active.mean()) / active_std
        if active_std > 1e-12
        else None,
    }


def _quarter_results(result: LaneBBacktestResult) -> list[dict[str, Any]]:
    dates = result.rebalance_dates
    quarters = []
    for index, start in enumerate(dates):
        stop = dates[index + 1] if index + 1 < len(dates) else END + timedelta(days=1)
        lo, hi = bisect_left(result.daily_dates, start), bisect_left(result.daily_dates, stop)
        quarters.append(
            {
                "rebalance": _day(start),
                "last_session": _day(result.daily_dates[hi - 1]) if hi > lo else None,
                "complete_quarter": index + 1 < len(dates),
                "holdings": result.n_holdings_per_rebalance[index],
                "spearman_ic": result.ic_series[index],
            }
        )
    return quarters


def _slice(
    result: LaneBBacktestResult,
    quarters: list[dict[str, Any]],
    benchmark_closes: dict[datetime, float],
    pre_start: datetime,
    start: datetime,
    end: datetime,
) -> dict[str, Any]:
    dates = result.daily_dates
    lo = bisect_left(dates, start)
    hi = bisect_left(dates, end + timedelta(days=1))
    if lo == hi:
        raise ValueError(f"no sessions in requested window: {_day(start)} to {_day(end)}")
    returns = result.daily_returns[lo:hi]
    nav = np.cumprod([1.0, *(1 + r for r in returns)])
    previous_sessions = [dates[lo - 1] if lo else pre_start, *dates[lo : hi - 1]]
    quote_count = sum(day in benchmark_closes for day in dates[lo:hi])
    paired = [
        (r, br)
        for day, previous, r, br in zip(
            dates[lo:hi],
            previous_sessions,
            returns,
            result.benchmark_daily_returns[lo:hi],
            strict=True,
        )
        if br is not None and day in benchmark_closes and previous in benchmark_closes
    ]
    pair_returns = [r for r, _ in paired]
    pair_benchmark = [br for _, br in paired]
    entry = benchmark_closes.get(previous_sessions[0])
    exit_ = benchmark_closes.get(dates[hi - 1])
    sharpe = sharpe_ratio(returns, periods_per_year=PER_YEAR)
    in_window = [q for q in quarters if _day(start) <= q["rebalance"] <= _day(end)]
    complete = [q for q in in_window if q["complete_quarter"] and q["last_session"] <= _day(end)]
    ic = [q["spearman_ic"] for q in complete if q["spearman_ic"] is not None]
    ic_mean, ic_std = _mean_std(ic)
    icir = ic_mean / ic_std if ic_mean is not None and ic_std else None
    t_block = block_bootstrap_t(np.asarray(ic), block_len=2, n_boot=2000, seed=42)
    return {
        "start_inclusive": _day(start),
        "end_inclusive": _day(end),
        "first_session": _day(dates[lo]),
        "last_session": _day(dates[hi - 1]),
        "sessions": hi - lo,
        "zero_return_sessions": returns.count(0.0),
        "total_return": float(nav[-1] - 1.0),
        "annual_return": float(nav[-1] ** (PER_YEAR / len(returns)) - 1.0),
        "sharpe": sharpe if isfinite(sharpe) and np.std(returns) > 0 else None,
        "max_drawdown": float(np.max(1 - nav / np.maximum.accumulate(nav))),
        "sessions_with_cost": sum(cost > 0 for cost in result.daily_costs[lo:hi]),
        "sum_daily_cost_fraction": sum(result.daily_costs[lo:hi]),
        "spy_quote_sessions": quote_count,
        "spy_matched_daily_returns": len(paired),
        "spy_pair_coverage": len(paired) / (hi - lo),
        "spy_entry_session": _day(previous_sessions[0]),
        "spy_entry_close": entry,
        "spy_exit_close": exit_,
        "spy_buy_hold_return": exit_ / entry - 1.0
        if entry is not None and exit_ is not None
        else None,
        **_beta_metrics(pair_returns, pair_benchmark),
        "rebalances": len(in_window),
        "complete_quarters": len(complete),
        "ic_n": len(ic),
        "ic_mean": ic_mean,
        "ic_std": ic_std,
        "icir": icir,
        "icir_after_30pct_haircut": 0.70 * icir if icir is not None else None,
        "ic_t": sqrt(len(ic)) * icir if icir is not None else None,
        "ic_block_t": t_block if isfinite(t_block) else None,
    }


def _case_summary(
    result: LaneBBacktestResult,
    cfg: LaneBBacktestConfig,
    closes: dict[datetime, float],
    prior: datetime,
) -> dict[str, Any]:
    quarters = _quarter_results(result)
    windows = {
        key: _slice(result, quarters, closes, prior, *bounds) for key, bounds in WINDOWS.items()
    }
    full = windows["full"]
    for report_key, backtest_value in (
        ("total_return", result.total_return),
        ("max_drawdown", result.max_drawdown),
        ("spy_buy_hold_return", result.benchmark_return),
        ("ic_mean", result.cross_sectional_ic_mean),
    ):
        observed = full[report_key]
        if observed != backtest_value and (
            observed is None or backtest_value is None or not isclose(observed, backtest_value)
        ):
            raise ValueError(f"full-window {report_key} differs from backtester")
    return {
        "stop_loss": cfg.per_idea_stop_loss_pct,
        "stale_exit_penalty": cfg.delisting_penalty_return,
        "unique_holdings": result.n_unique_tickers,
        "stale_exits": result.delisted_holdings_count,
        "windows": windows,
        "quarters": quarters,
    }


def _historic(repo: Path) -> dict[str, Any] | None:
    path = repo / HISTORIC
    if not path.is_file():
        return None
    if path.resolve(strict=True) != path:
        raise ValueError(f"expected regular historic report: {path}")
    previous = json.loads(path.read_text())
    return {
        "path": HISTORIC.as_posix(),
        "sha256": _sha256(path),
        "verdict": previous["verdict"],
        "full": previous["qualification_window"],
        "bear_2022": previous["bear_2022_window"],
        "ic_proxy_mean": previous["ic_screen"]["ic_mean"],
        "ic_proxy_t": previous["ic_screen"]["t_block"],
    }


def audit(repo: Path) -> dict[str, Any]:
    source = LocalSimFinCsv(repo)
    prices = source.daily_prices()
    spy = prices.filter((pl.col("Ticker") == "SPY") | (pl.col("SimFinId") == SPY_ID))
    if spy.height and spy.select("Ticker", "SimFinId").unique().rows() != [("SPY", SPY_ID)]:
        raise ValueError("unexpected SimFin SPY ticker/ID mapping")
    valid_spy = spy.filter(pl.col("Adj. Close").is_finite() & (pl.col("Adj. Close") > 0))
    closes = {
        datetime.combine(day, datetime.min.time()): close
        for day, close in valid_spy.select("Date", "Adj. Close").iter_rows()
    }
    if len(closes) != valid_spy.height:
        raise ValueError("duplicate adjusted SPY quote date")
    first_price, last_price = prices.select(
        pl.col("Date").min().alias("first"), pl.col("Date").max().alias("last")
    ).row(0)
    if first_price is None or last_price is None:
        raise ValueError("no price dates in the CSV")
    prior = prices.filter(pl.col("Date") < START.date())["Date"].max()
    if not isinstance(prior, date):
        raise ValueError("no market session before the start date")
    prior = datetime.combine(prior, datetime.min.time())
    cases = []
    for stop, penalty in product((None, 0.05, 0.15), (0.0, -0.30)):
        cfg = replace(BASE, per_idea_stop_loss_pct=stop, delisting_penalty_return=penalty)
        result = LaneBBacktester(source, cfg).run(
            start_date=START, end_date=END + timedelta(days=1)
        )
        cases.append(_case_summary(result, cfg, closes, prior))
    if any(case["windows"]["full"]["last_session"] != _day(END) for case in cases):
        raise ValueError("requested final session missing from input")
    for case in cases:
        full, bear, validation = (
            case["windows"][key] for key in ("full", "bear_2022", "validation")
        )
        case["diagnostic_gates"] = {
            "full_alpha_positive": (full["annual_alpha"] or 0) > 0,
            "validation_alpha_positive": (validation["annual_alpha"] or 0) > 0,
            "bear_sharpe_positive": (bear["sharpe"] or 0) > 0,
            "full_ic_positive": (full["ic_mean"] or 0) > 0,
            "full_haircut_icir_above_005": (full["icir_after_30pct_haircut"] or 0) > 0.05,
            "full_ic_block_t_above_25": (full["ic_block_t"] or 0) > 2.5,
        }
    robust = [all(case["diagnostic_gates"].values()) for case in cases]
    return {
        "study": "Wave 4B Lane B offline diagnostic",
        "lane_state": "REJECTED_TREE_INTEGRITY",
        "diagnostic_decision": "GO"
        if any(a and b for a, b in zip(robust[::2], robust[1::2], strict=True))
        else "KILL",
        "decision_rule": (
            "A stop setting must pass every diagnostic gate under both stale penalties. "
            "Undefined gates fail."
        ),
        "config_before_grid_overrides": asdict(BASE),
        "return_price": "Adj. Close",
        "data": "data/simfin",
        "inputs": source.inputs,
        "first_price_date": first_price.isoformat(),
        "last_price_date": last_price.isoformat(),
        "spy_source": {
            "ticker": "SPY",
            "simfin_id": SPY_ID,
            "csv_rows": spy.height,
            "valid_adjusted_closes": len(closes),
            "first_valid_date": _day(min(closes)) if closes else None,
            "last_valid_date": _day(max(closes)) if closes else None,
        },
        "code_sha256": {
            "lane_b_audit.py": _sha256(Path(__file__)),
            "lane_b_backtester.py": _sha256(Path(lane_b_backtester.__file__)),
        },
        "versions": {"numpy": np.__version__, "polars": pl.__version__},
        "historic": _historic(repo),
        "cases": cases,
    }


def _number(value: float | None, spec: str = ".3f") -> str:
    return "n/a" if value is None else format(value, spec)


def render(report: dict[str, Any]) -> str:
    cases = report["cases"]
    spy = report["spy_source"]
    sample = cases[0]["windows"]["full"]
    first_funded = next((q["rebalance"] for q in cases[0]["quarters"] if q["holdings"]), "n/a")
    lines = [
        "# Wave 4B Lane B composite audit",
        "",
        f"**Diagnostic decision** `{report['diagnostic_decision']}`. "
        f"Lane B status is `{report['lane_state']}`.",
        "",
        report["decision_rule"],
        "",
        "## Inputs and method",
        "",
        f"The price CSV spans {report['first_price_date']} through {report['last_price_date']}. "
        f"The audit covers {sample['start_inclusive']} through {sample['end_inclusive']} "
        f"inclusive across {sample['sessions']} observed sessions per case. "
        f"The no-stop, zero-penalty case first filled positions on the {first_funded} rebalance. "
        "Short history limits the 20-observation liquidity and 252-observation trailing return "
        "signals. The audit retains initial cash sessions.",
        "",
        "Train (2020-10-01 through 2023-12-31), bear 2022, and validation (2024-01-01 through "
        "2025-08-14) are historical slices of each continuous run. Quarterly selection uses "
        "the BL-726 weights and threshold with up to 15 selections, raw price ≥ $5, "
        "and a trailing 20-observation average raw dollar volume ≥ $2M. Portfolio and SPY marks "
        "use `Adj. Close`. Net returns include 20 bps per side of rebalance turnover and stop "
        "exits. Stops mark the breach close and put the slot in cash from the next session. "
        "The two stale-exit penalties apply after five missing sessions. Sizing is equal weight "
        "when slots fill at rebalance, subject to the backtester’s suspended-position rules.",
        "",
        f"SPY (`{spy['simfin_id']}`) has {spy['csv_rows']} rows and "
        f"{spy['valid_adjusted_closes']} valid adjusted closes in the CSV. "
        f"The full window has {sample['spy_quote_sessions']}/{sample['sessions']} SPY quotes "
        f"and {sample['spy_matched_daily_returns']}/{sample['sessions']} matched daily returns. "
        f"The entry mark is {sample['spy_entry_session']}. Each slice fits its own intercept "
        "and beta using paired daily returns requiring adjacent session closes. Annual alpha "
        "is 252 × the daily intercept at a zero risk-free rate. Residual IR is annual alpha "
        "divided by annualized residual volatility. JSON also includes active IR, calculated "
        "on daily Lane B minus SPY returns.",
        "",
        "Quarterly IC is Spearman correlation of composite scores with adjusted forward returns "
        "across liquid names with both endpoint closes, before the selection threshold and "
        "top-N cutoff. The final partial quarter contributes portfolio returns only. JSON "
        "includes each quarterly IC, standard t, and moving-block bootstrap t (two-quarter "
        "blocks, 2,000 draws, seed 42).",
        "",
        "## Net results by window",
        "",
        "| Stop | Stale penalty | Window | Sessions | Total | Annual | Sharpe | Max DD | "
        "SPY pairs | SPY total | Beta | Ann. alpha | Residual IR | IC mean (n) | IC block t |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for case in cases:
        stop = _number(case["stop_loss"], ".0%") if case["stop_loss"] is not None else "None"
        penalty = _number(case["stale_exit_penalty"], ".0%")
        for name, m in case["windows"].items():
            cells = [stop, penalty, name, str(m["sessions"])]
            cells.extend(
                _number(m[k], f)
                for k, f in [
                    ("total_return", ".2%"),
                    ("annual_return", ".2%"),
                    ("sharpe", ".3f"),
                    ("max_drawdown", ".2%"),
                ]
            )
            cells.append(f"{m['spy_matched_daily_returns']}/{m['sessions']}")
            cells.extend(
                _number(m[k], f)
                for k, f in [
                    ("spy_buy_hold_return", ".2%"),
                    ("beta", ".3f"),
                    ("annual_alpha", ".2%"),
                    ("residual_ir", ".3f"),
                ]
            )
            cells.extend([f"{_number(m['ic_mean'])} ({m['ic_n']})", _number(m["ic_block_t"])])
            lines.append("| " + " | ".join(cells) + " |")
    lines.extend(
        [
            "",
            "## Diagnostic gates",
            "",
            "| Stop | Stale penalty | Stale exits | Full alpha > 0 | Validation alpha > 0 | "
            "Bear Sharpe > 0 | Full IC > 0 | Haircut ICIR > 0.05 | Full IC block t > 2.5 |",
            "|---|---|---:|:---:|:---:|:---:|:---:|:---:|:---:|",
        ]
    )
    for case in cases:
        stop = _number(case["stop_loss"], ".0%") if case["stop_loss"] is not None else "None"
        penalty = _number(case["stale_exit_penalty"], ".0%")
        gates = ["pass" if passed else "fail" for passed in case["diagnostic_gates"].values()]
        lines.append("| " + " | ".join([stop, penalty, str(case["stale_exits"]), *gates]) + " |")
    lines.extend(["", "## Historical comparison", ""])
    historic = report["historic"]
    if historic is None:
        lines.append("The local BL-727 report was unavailable.")
    else:
        current = cases[2]["windows"]
        lines.extend(
            [
                "BL-727 recorded `REJECTED_TREE_INTEGRITY`. The comparison uses this audit’s "
                "5% stop and 0% stale penalty. The window start, session construction, costs, "
                "liquidity, and causality rules all differ. "
                f"[BL-727 source]({Path(historic['path']).with_suffix('.md').name})",
                "",
                "| Window | Measure | BL-727 | Wave 4B |",
                "|---|---|---:|---:|",
            ]
        )
        for name in ("full", "bear_2022"):
            for label, old, new, spec in (
                ("Sessions", "n_bars", "sessions", "d"),
                ("Total", "total_return", "total_return", ".2%"),
                ("Annual", "annual_return", "annual_return", ".2%"),
                ("Sharpe", "observed_sharpe", "sharpe", ".3f"),
                ("Max DD", "max_drawdown", "max_drawdown", ".2%"),
            ):
                lines.append(
                    f"| {name} | {label} | {_number(historic[name][old], spec)} "
                    f"| {_number(current[name][new], spec)} |"
                )
        lines.extend(
            [
                "",
                f"The archived IC proxy mean was {_number(historic['ic_proxy_mean'])}. "
                f"The quarterly cross-sectional mean is {_number(current['full']['ic_mean'])}. "
                "BL-727 used its own portfolio returns as a factor proxy. "
                "Historic beta-adjusted alpha and residual IR were unavailable.",
            ]
        )
    lines.extend(
        [
            "",
            "## Limitations and rerun",
            "",
            "The bulk snapshot has date-level publication and restatement timestamps and "
            "incomplete as-filed history. Adjusted prices and the observed session calendar "
            "inherit vendor coverage and corporate action adjustments. IC omits missing "
            "endpoints, which can bias the estimate. Stale recovery is assumed. The close-only "
            "model omits overnight stop gaps, market impact, and terminal liquidation costs. "
            "The declared 40% volatility target has no sizing effect. The six settings share "
            "one historical sample. Formal BL-726 qualification requires a separate review.",
            "",
            "From the repository root with the research dependencies installed.",
            "",
            "```bash",
            "unshare --user --map-root-user --net env -i PATH=/usr/bin:/bin \\",
            "  UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 UV_OFFLINE=1 \\",
            "  OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 POLARS_MAX_THREADS=4 \\",
            "  .venv/bin/python -m analytics.research.lane_b_audit",
            "```",
            "",
            "JSON includes CSV and source hashes, package versions and all six case summaries.",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=REPORT_DIR)
    args = parser.parse_args()
    repo = Path.cwd().resolve()
    report = audit(repo)
    text = render(report)
    serialized = json.dumps(report, allow_nan=False, indent=2) + "\n"
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for suffix, content in (("json", serialized), ("md", text)):
        path = args.output_dir / f"{REPORT_NAME}.{suffix}"
        path.write_text(content, encoding="utf-8")
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
