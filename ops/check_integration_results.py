"""Require executed integration tests and zero skips independently of pytest exit."""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def main(path: Path) -> int:
    root = ET.parse(path).getroot()
    cases = root.findall(".//testcase")
    skipped = sum(case.find("skipped") is not None for case in cases)
    errors = sum(case.find("error") is not None for case in cases)
    failed = sum(case.find("failure") is not None for case in cases)
    selected = len(cases)
    executed = selected - skipped - errors
    print(
        f"selected={selected} executed={executed} failed={failed} skipped={skipped} errors={errors}"
    )
    return int(not selected or not executed or bool(skipped or errors or failed))


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
