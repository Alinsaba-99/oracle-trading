"""Project raw replay output onto market, execution and gate evidence, not wall time."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def freeze(source: Path, output: Path) -> None:
    result = json.loads(source.read_bytes())
    summary = result["summary"]
    observations = result["observations"]
    if not (summary["period_count"] > 0 and summary["executed_variant_count"] > 0):
        raise ValueError("Replay did not execute periods and variants")
    if not observations or summary["observation_count"] != len(observations):
        raise ValueError("Replay did not produce its claimed observations")
    # The raw reports are retained. Only metering and report wall time are excluded;
    # no trade, input identity, attribution, observed order time, or verdict is masked.
    del result["generated_at"]
    del summary["worst_decision_latency_ms_p95"]
    for observation in observations:
        del observation["metrics"]["decision_latency_ms_p95"]
        del observation["metrics"]["engine_runtime_ms"]
    encoded = json.dumps(result, allow_nan=False, sort_keys=True, separators=(",", ":"))
    output.write_text(encoded + "\n", encoding="utf-8")
    print(
        f"{summary['period_count']} periods, {len(observations)} observations, "
        f"{summary['executed_variant_count']} variants, verdict={result['decision']}"
    )


if __name__ == "__main__":
    freeze(Path(sys.argv[1]), Path(sys.argv[2]))
