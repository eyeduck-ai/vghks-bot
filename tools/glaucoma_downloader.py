"""Standalone glaucoma collection with a runtime roster. No embedded patient identifiers."""
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.retina_downloader import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(glaucoma=True))
