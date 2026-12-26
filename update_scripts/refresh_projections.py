"""Compatibility entry point; use get_projections_stats.py --mode preseason."""
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from update_scripts.get_projections_stats import main as download_main


def main(argv=None):
    download_main(["--mode", "preseason", *(sys.argv[1:] if argv is None else argv)])


if __name__ == "__main__":
    main()
