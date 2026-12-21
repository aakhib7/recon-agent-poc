"""Ingest and profile source files (deterministic code)."""
from pathlib import Path

import pandas as pd


def load(paths: dict[str, str]) -> dict[str, pd.DataFrame]:
    return {k: pd.read_csv(Path(p)) for k, p in paths.items()}


def profile(frames: dict[str, pd.DataFrame]) -> dict:
    out = {}
    for name, df in frames.items():
        cols = []
        for c in df.columns:
            s = df[c]
            cols.append({
                "column": c,
                "dtype": str(s.dtype),
                "nulls": int(s.isna().sum()),
                "distinct": int(s.nunique()),
                "samples": [str(v) for v in s.dropna().head(3).tolist()],
            })
        out[name] = {"rows": len(df), "columns": cols}
    return out
