"""Load historical scripts explicitly without changing the test import path."""

from importlib import import_module
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_ROOT = REPO_ROOT / "archive" / "research-scripts"


def import_research_script(name: str) -> ModuleType:
    # The archive directory name is valid for importlib, not for an import statement.
    return import_module(f"archive.research-scripts.{name}")
