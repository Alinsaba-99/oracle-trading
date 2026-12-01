"""Desk reports over an explicit bounded input file; no fetching or trading."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def handle_agent_status(_args: argparse.Namespace) -> int:
    from desk_analysts.client import DeskClientError, DeskSettings

    try:
        DeskSettings.from_env()
    except DeskClientError:
        print("Desk gateway not configured (LLM_BASE and LLM_MODEL).")
        return 1
    print("Desk configured (not probed): fundamental, macro, sentiment, technical, lateral.")
    return 0


async def handle_agent_run(args: argparse.Namespace) -> int:
    from desk_analysts.analysts import DeskEvidence
    from desk_analysts.client import DeskClientError, DeskSettings, OpenAICompatibleClient
    from desk_analysts.synthesizer import synthesize

    try:
        path = Path(args.evidence)
        # This command does not accept env files as data or consult shell configuration.
        if path.suffix != ".json" or not path.is_file() or path.stat().st_size > 16_384:
            raise ValueError("Expected bounded JSON evidence")
        evidence = DeskEvidence.model_validate_json(path.read_bytes())
        client = OpenAICompatibleClient(DeskSettings.from_env())
    except (OSError, ValueError, DeskClientError):
        print(
            "Desk requires a valid JSON evidence file and gateway configuration.", file=sys.stderr
        )
        return 2
    report = await synthesize(evidence, client)
    print(report.model_dump_json(indent=2))
    return int(any(row.status == "gateway_unavailable" for row in report.reports))
