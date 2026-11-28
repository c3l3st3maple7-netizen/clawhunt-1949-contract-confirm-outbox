#!/usr/bin/env python3
"""Write docs/openapi.json from the app, so the checked-in description cannot drift."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DOC_DATABASE_URL", "sqlite://")

from app.main import app  # noqa: E402


def main() -> int:
    target = ROOT / "docs" / "openapi.json"
    spec = app.openapi()
    target.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {target.relative_to(ROOT)} ({len(spec['paths'])} paths)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
