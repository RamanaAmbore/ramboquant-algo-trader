#!/usr/bin/env python3
"""Stage: preflight — independently runnable (python scripts/hygiene/stages/preflight.py [--dry-run]); prints one JSON result line."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hyglib.stagelib import main  # noqa: E402

sys.exit(main("preflight"))
