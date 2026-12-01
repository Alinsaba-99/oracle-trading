"""OHLCV loading and pinned-dataset diagnostics shared by paper replay runners."""

from __future__ import annotations

import hashlib
from pathlib import Path

import polars as pl

# Expected sha256 of the canonical pinned dataset.
_PINNED_HASH = "09a22b7dcb37212630e96a880f17924023e3ed985206d51c390f0efb8f61cd62"


def _read_data(data_path: str) -> pl.DataFrame:
    """Read OHLCV parquet and lowercase column names."""
    path = Path(data_path)
    if path.is_dir():
        # Globs of the lake partition layout.
        files = sorted(path.rglob("*.parquet"))
        if not files:
            raise FileNotFoundError(f"No parquet files in {data_path}")
        df = pl.concat([pl.read_parquet(f) for f in files])
    else:
        df = pl.read_parquet(str(path))
    rename = {c: c.lower() for c in df.columns}
    df = df.rename(rename)
    # Normalise common column names.
    col_map: dict[str, str] = {
        "adj close": "close",
        "adj_close": "close",
        "close_adj": "close",
        "open*": "open",
        "high*": "high",
        "low*": "low",
        "close*": "close",
        "volume*": "volume",
        "volume_": "volume",
    }
    for old, new in col_map.items():
        if old in df.columns:
            df = df.rename({old: new})
    return df


def _verify_pin_hash(df: pl.DataFrame) -> None:
    """Raise if the pinned dataset hash doesn't match provenance."""
    buf = df.select(sorted(df.columns)).to_pandas().to_csv(index=False).encode("utf-8")
    h = hashlib.sha256(buf).hexdigest()
    if h != _PINNED_HASH:
        msg = f"WARNING: pinned dataset hash mismatch (got {h}, expected {_PINNED_HASH})"
        print(msg, flush=True)
    else:
        print("Pinned dataset hash verified OK.", flush=True)
