#!/usr/bin/env python3
"""Generate/check the backend default-world mirror from the canonical source."""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "scenarios" / "default_world.yaml"
TARGET = ROOT / "backend" / "app" / "scenarios" / "default_world.yaml"
def sha256(data: bytes) -> str: return hashlib.sha256(data).hexdigest()
def check() -> int:
    source = SOURCE.read_bytes()
    if not TARGET.is_file():
        print(f"ERROR: generated default world is missing: {TARGET}"); return 1
    target = TARGET.read_bytes()
    if target != source:
        print(f"ERROR: generated default world drifted: source={sha256(source)} target={sha256(target)}"); return 1
    print(f"default-world mirror OK sha256={sha256(source)} bytes={len(source)}"); return 0
def write() -> int:
    source = SOURCE.read_bytes(); TARGET.parent.mkdir(parents=True, exist_ok=True)
    temporary = TARGET.with_suffix(".yaml.tmp"); temporary.write_bytes(source); temporary.replace(TARGET)
    print(f"generated {TARGET} sha256={sha256(source)} bytes={len(source)}"); return 0
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__); mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true"); mode.add_argument("--write", action="store_true")
    args = parser.parse_args(argv); return check() if args.check else write()
if __name__ == "__main__": raise SystemExit(main())
