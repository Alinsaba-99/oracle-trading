"""Read a fixed watchlist via GitHub REST; never clone, install, or apply anything."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx

from audit.radar import run_radar
from audit.repo_health import ROOT, write_json


def main() -> int:
    root = ROOT / "reports/radar"
    cache_path = root / ".etag_cache.json"
    try:
        cache = json.loads(cache_path.read_bytes()) if cache_path.is_file() else {}
        if not isinstance(cache, dict):
            raise ValueError("Invalid radar cache")
        with httpx.Client(
            trust_env=False,
            follow_redirects=False,
            timeout=12.0,
            headers={
                "User-Agent": "oracle-lean-v2-radar",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        ) as client:
            report, failed = run_radar(ROOT, client, cache)
        day = datetime.now(UTC).date().isoformat()
        write_json(cache_path, cache)
        write_json(root / f"{day}-deltas.json", {**report, "date_utc": day})
    except (OSError, ValueError, KeyError, TypeError):
        print("Radar input or cache unavailable; no adoption performed.")
        return 2
    print(f"Radar {report['status']}: {len(report['cards'])} cards; metadata only.")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
