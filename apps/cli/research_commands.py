"""Read only the two checked-in AC-07 drafts, never a dataset path."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

from analytics.research.ablation_harness import validate_draft
from analytics.research.registry import TestKind

_ROOT = Path(__file__).resolve().parents[2]
_KINDS: tuple[TestKind, ...] = ("alpha", "veto")


def handle_ac07_verify_spec() -> int:
    docs = {}
    try:
        for kind in _KINDS:
            path = _ROOT / "docs/research/prereg" / f"INTEL-AC07-{kind.upper()}-DRAFT.md"
            if path.resolve(strict=True) != path or not path.is_file():
                raise ValueError("Expected a regular tracked draft path")
            data = path.read_bytes()
            spec = validate_draft(data.decode("utf-8"), kind)
            docs[kind] = {
                "sha256": hashlib.sha256(data).hexdigest(),
                **spec.model_dump(mode="json"),
            }
    except (OSError, ValueError):
        print("AC-07 draft specification invalid; no data accessed.", file=sys.stderr)
        return 1
    print(json.dumps(docs, sort_keys=True, allow_nan=False))
    return 0


def handle_crypto_sync(args: argparse.Namespace) -> int:
    """Download the declared universe, then publish the two-partition pin.

    Network is the only side effect.  The holdout frames are written by
    ``sync_dataset`` and hashed by ``build_pin``; this entrypoint prints no
    number that was computed from them.
    """
    from analytics.research.crypto_dataset import (
        DATA_ROOT,
        PIN_PATH,
        SYMBOLS,
        DatasetError,
        build_pin,
        sync_dataset,
    )

    root = Path(args.root) if args.root else DATA_ROOT
    pin_path = Path(args.pin) if args.pin else PIN_PATH
    chosen: tuple[str, ...] = SYMBOLS
    if args.symbols:
        chosen = tuple(part.strip() for part in str(args.symbols).split(",") if part.strip())
        unknown = [symbol for symbol in chosen if symbol not in SYMBOLS]
        if unknown:
            print(f"Unknown symbols: {unknown}", file=sys.stderr)
            return 2
    start = date(2022, 1, 1)
    if args.start:
        try:
            year_text, month_text = str(args.start).split("-", 1)
            start = date(int(year_text), int(month_text), 1)
        except ValueError:
            print(f"--start must be YYYY-MM, got {args.start!r}", file=sys.stderr)
            return 2
    try:
        manifest = sync_dataset(root=root, symbols=chosen, start=start, workers=args.workers)
        pin = build_pin(root=root, pin_path=pin_path)
    except DatasetError as err:
        print(f"crypto-sync failed: {err}", file=sys.stderr)
        return 1

    symbols_block = manifest.get("symbols")
    gaps = manifest.get("gaps")
    discovery = pin.get("discovery")
    digest = discovery.get("digest") if isinstance(discovery, dict) else None
    print(
        json.dumps(
            {
                "root": str(root),
                "pin": str(pin_path),
                "last_month": manifest.get("last_month"),
                "symbols": len(chosen),
                "rows": symbols_block if isinstance(symbols_block, dict) else {},
                "gaps": len(gaps) if isinstance(gaps, list) else None,
                "discovery_digest": digest,
                "survivorship_bias_status": pin.get("survivorship_bias_status"),
            },
            sort_keys=True,
            default=str,
        )
    )
    return 0


def handle_discovery_run(args: argparse.Namespace) -> int:
    """Run one frozen discovery sprint; delegated to analytics/research/loop.py."""
    from analytics.research.loop import handle_discovery_run as run

    return run(args)


def handle_discovery_summary(args: argparse.Namespace) -> int:
    """Read the research registry back; no dataset is opened."""
    from analytics.research.loop import handle_discovery_summary as summarise

    return summarise(args)
