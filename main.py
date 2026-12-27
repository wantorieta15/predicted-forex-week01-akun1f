"""Sandbox entrypoint for predicted-forex-week-01.

Copies the bind receipt PREDICTED.json (from /bot/PREDICTED.json when the
harness mounts it there, otherwise ./PREDICTED.json beside this file) into
$MAKEFUN_OUTPUT_DIR (default /output). No network, no secrets.
"""

from __future__ import annotations

import os
from pathlib import Path


def main() -> int:
    here = Path(__file__).resolve().parent
    candidates = [Path("/bot/PREDICTED.json"), here / "PREDICTED.json", Path("PREDICTED.json")]
    source = next((p for p in candidates if p.is_file()), None)
    if source is None:
        raise SystemExit("PREDICTED.json not found in /bot or beside main.py")

    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "").strip() or "/output")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "PREDICTED.json"

    data = source.read_bytes()
    # Write directly (no temp file + rename): the grader runs as another uid
    # and must be able to read the result, so force mode 0644 explicitly.
    with open(out_path, "wb") as fh:
        fh.write(data)
    os.chmod(out_path, 0o644)
    print(f"copied {source} -> {out_path} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
