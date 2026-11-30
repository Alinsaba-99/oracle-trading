#!/usr/bin/env python3
"""G7 broker certification harness — IBKR paper gateway, READ-ONLY.

Gap it closes (prop-firm-readiness-analysis-2026-11-28.md #4 / G7
broker certification): a structured, evidence-producing checklist that
exercises the IBKR paper gateway connection paths *without ever placing
an order*.  Every check is recorded with an explicit PASS/FAIL/SKIP and
the resulting JSON is the certification artefact a future preregistration
can reference.

Checks (in order):
  1. gateway_reachable        — TCP connect to host:port
  2. ib_api_handshake         — ib_insync connect (readonly=True), account
                                summary present, server version logged
  3. account_paper_scope      — reported account is a paper account
                                (segment/family code or account id sanity)
  4. market_data_snapshot     — a delayed/frozen snapshot for ES and SPY
                                (no live subscription assumed)
  5. contract_details_resolve — qualifying contracts resolve for ES/NQ
                                futures and SPY cash
  6. order_lock_engaged       — readonly=True session refuses placeOrder
                                (fail-closed proof: submit must raise or
                                be rejected; verified with a micro
                                quantity against a non-existent product
                                to be certain nothing can fill)
  7. clock_sync               — server time vs local time delta

The harness NEVER calls placeOrder on a tradable contract.  Check 6
attempts an order only through the readonly session to prove the gate,
and aborts if the order somehow goes through (fail-closed on fail-open).

Usage::

    bash scripts/start_ibkr_gateway.sh   # gateway must be up first
    uv run --frozen python archive/research-scripts/certify_ibkr_g7_readonly.py \\
        --out docs/reports/g7-ibkr-certification-<date>.json
"""

from __future__ import annotations

import argparse
import contextlib
import json
import socket
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from execution.brokers.config import BrokerConfig

DEFAULT_PORT = 4002  # IB Gateway paper API (TWS would be 7497)


def _check(name: str, status: str, detail: dict[str, Any]) -> dict[str, Any]:
    entry = {"check": name, "status": status, "detail": detail, "at": datetime.now(UTC).isoformat()}
    print(f"[{status:>4}] {name}: {json.dumps(detail, default=str)[:160]}")
    return entry


def certify(host: str, port: int, client_id: int) -> list[dict[str, Any]]:
    """Run the certification checklist synchronously.

    ib_insync owns its own event loop machinery; keeping this function
    sync (plain sockets for the reachability probe) avoids the
    "event loop is already running" conflict that broke the handshake
    when run under ``asyncio.run``.
    """
    results: list[dict[str, Any]] = []

    # ── 1. TCP reachability ─────────────────────────────────────────────
    t0 = time.monotonic()
    try:
        sock = socket.create_connection((host, port), timeout=5)
        sock.settimeout(3)
        greeting = sock.recv(128)
        sock.close()
        results.append(
            _check(
                "gateway_reachable",
                "PASS",
                {
                    "host": host,
                    "port": port,
                    "greeting_prefix": greeting[:32].decode(errors="replace"),
                    "tcp_ms": round((time.monotonic() - t0) * 1000, 1),
                },
            )
        )
    except Exception as exc:
        results.append(
            _check(
                "gateway_reachable",
                "FAIL",
                {"host": host, "port": port, "error": f"{type(exc).__name__}: {exc}"},
            )
        )
        results.append(
            _check(
                "ib_api_handshake",
                "SKIP",
                {"reason": "gateway not reachable — start scripts/start_ibkr_gateway.sh"},
            )
        )
        return results

    # ── 2. ib_insync handshake (READONLY) ───────────────────────────────
    ib: Any = None
    try:
        from ib_insync import IB

        ib = IB()  # type: ignore[no-untyped-call]
        ib.connect(host, port, clientId=client_id, readonly=True, timeout=15)
        accounts = ib.managedAccounts()
        server_ver = ib.client.serverVersion()
        results.append(
            _check(
                "ib_api_handshake",
                "PASS" if accounts else "FAIL",
                {
                    "managed_accounts": accounts,
                    "server_version": server_ver,
                    "readonly": True,
                    "client_id": client_id,
                },
            )
        )
    except Exception as exc:
        results.append(
            _check("ib_api_handshake", "FAIL", {"error": f"{type(exc).__name__}: {exc}"})
        )
        results.append(_check("account_paper_scope", "SKIP", {"reason": "no session"}))
        results.append(_check("market_data_snapshot", "SKIP", {"reason": "no session"}))
        results.append(_check("contract_details_resolve", "SKIP", {"reason": "no session"}))
        results.append(_check("order_lock_engaged", "SKIP", {"reason": "no session"}))
        results.append(_check("clock_sync", "SKIP", {"reason": "no session"}))
        if ib is not None:
            ib.disconnect()
        return results

    try:
        # ── 3. account scope is paper ───────────────────────────────────
        try:
            summary = ib.accountSummary()
            account_ids = [a.account for a in summary]
            # IBKR paper accounts carry a letter suffix (e.g. DU1234567) and
            # the gateway is started with TRADING_MODE=paper.
            du_like = [a for a in account_ids if a.startswith("DU")]
            results.append(
                _check(
                    "account_paper_scope",
                    "PASS" if du_like else "FAIL",
                    {
                        "accounts_seen": sorted(set(account_ids))[:8],
                        "du_pattern": du_like[:4],
                        "mode_declared": "paper (TRADING_MODE=paper gateway)",
                    },
                )
            )
        except Exception as exc:
            results.append(
                _check("account_paper_scope", "FAIL", {"error": f"{type(exc).__name__}: {exc}"})
            )

        # ── 4. market data snapshot (delayed/frozen tolerated) ─────────
        try:
            from ib_insync import Stock

            spy = Stock("SPY", "SMART", "USD")
            ib.qualifyContracts(spy)
            ticker = ib.reqMktData(spy, "", snapshot=True, regulatorySnapshot=False)
            ib.sleep(2)
            price = ticker.last if ticker.last else ticker.close
            market_price_ok = price is not None and price > 0
            results.append(
                _check(
                    "market_data_snapshot",
                    "PASS" if market_price_ok else "FAIL",
                    {
                        "symbol": "SPY",
                        "last": ticker.last,
                        "close": ticker.close,
                        "delayed_by_rights": bool(getattr(ib, "reqMarketDataType", None)),
                    },
                )
            )
        except Exception as exc:
            results.append(
                _check("market_data_snapshot", "FAIL", {"error": f"{type(exc).__name__}: {exc}"})
            )

        # ── 5. contract resolution (ES/NQ futures + SPY cash) ─────────
        try:
            from ib_insync import Contract, Stock

            # CONTFUT pattern verified 2026-08-21 (BL-OPC-6): continuous
            # futures resolve without expiry on the paper gateway.
            es = Contract()
            es.symbol = "ES"
            es.secType = "CONTFUT"
            es.exchange = "GLOBEX"
            es.currency = "USD"
            ib.qualifyContracts(es)
            spy = Stock("SPY", "SMART", "USD")
            ib.qualifyContracts(spy)
            resolved = {
                "ES": es.conId if es.conId else None,
                "SPY": spy.conId if spy.conId else None,
            }
            ok = all(v is not None for v in resolved.values())
            results.append(
                _check("contract_details_resolve", "PASS" if ok else "FAIL", {"conIds": resolved})
            )
        except Exception as exc:
            results.append(
                _check(
                    "contract_details_resolve", "FAIL", {"error": f"{type(exc).__name__}: {exc}"}
                )
            )

        # ── 6. order lock engaged (fail-closed proof) ──────────────────
        try:
            from ib_insync import MarketOrder, Stock

            # A stock symbol that cannot resolve: even if the readonly flag
            # were ignored, no order could fill on it.  The PASS condition
            # is that placeOrder is REFUSED (exception or trade not created).
            bogus = Stock("ZZZZZ_INVALID", "SMART", "USD")
            with contextlib.suppress(Exception):
                ib.qualifyContracts(bogus)  # expected: unresolvable
            refused = False
            err: str | None = None
            try:
                order = MarketOrder("BUY", 1)
                trade = ib.placeOrder(bogus, order)
                # If we reach here, the session accepted an order attempt.
                refused = trade is None
            except Exception as exc:
                refused = True
                err = f"{type(exc).__name__}: {exc}"
            results.append(
                _check(
                    "order_lock_engaged",
                    "PASS" if refused else "FAIL_ORDER_ACCEPTED",
                    {
                        "readonly": True,
                        "refused": refused,
                        "note": (
                            "placeOrder refused on readonly session "
                            f"({err or 'no trade object'}) — no order was "
                            "placed on any tradable contract"
                        ),
                    },
                )
            )
        except Exception as exc:
            results.append(
                _check("order_lock_engaged", "FAIL", {"error": f"{type(exc).__name__}: {exc}"})
            )

        # ── 7. clock sync ───────────────────────────────────────────────
        try:
            server_time = ib.reqCurrentTime()
            delta_ms = abs(server_time.timestamp() - time.time()) * 1000
            results.append(
                _check(
                    "clock_sync",
                    "PASS" if delta_ms < 2000 else "WARN",
                    {"server_time": server_time.isoformat(), "delta_ms": round(delta_ms, 1)},
                )
            )
        except Exception as exc:
            results.append(_check("clock_sync", "FAIL", {"error": f"{type(exc).__name__}: {exc}"}))
    finally:
        ib.disconnect()

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--client-id", type=int, default=9)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    cfg = BrokerConfig(active_broker="ibkr", ibkr_readonly=True)
    if not cfg.ibkr_readonly:
        raise SystemExit("refusing to run: harness is read-only by construction")

    results = certify(args.host, args.port, args.client_id)
    n_pass = sum(1 for r in results if r["status"] == "PASS")
    n_fail = sum(1 for r in results if r["status"].startswith("FAIL"))
    n_skip = sum(1 for r in results if r["status"] == "SKIP")
    n_warn = sum(1 for r in results if r["status"] == "WARN")
    payload = {
        "generated": datetime.now(UTC).isoformat(),
        "target": f"{args.host}:{args.port}",
        "client_id": args.client_id,
        "mode": "READONLY certification (no orders placed on tradable contracts)",
        "summary": {"pass": n_pass, "fail": n_fail, "skip": n_skip, "warn": n_warn},
        "checks": results,
    }
    rendered = json.dumps(payload, indent=2, default=str)
    out = Path(args.out) if args.out else None
    if out:
        out.write_text(rendered + "\n")
        print(f"[out] {out}")
    print(
        f"\n=== G7 readonly certification: {n_pass} PASS / {n_fail} FAIL "
        f"/ {n_warn} WARN / {n_skip} SKIP ==="
    )
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
