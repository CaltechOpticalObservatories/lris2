"""Serve the slitmask design page: ``uv sync --extra slitmask-web``, then
``cd gui && uv run python -m slitmask_web``."""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

import waitress

from .web import create_app, load_row_presets

# The lab CSU's placement, for the "rows the lab CSU has bars on" choice
DEFAULT_CSU_CONFIG = Path(__file__).resolve().parents[2] / "config" / "csu" / "csu.yaml"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8070)
    parser.add_argument("--csu-config", type=Path, default=DEFAULT_CSU_CONFIG,
                        help="csu daemon config whose placement gives the lab rows")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    app = create_app(row_presets=load_row_presets(args.csu_config))
    logging.getLogger(__name__).info("slitmask web on http://%s:%d", args.host, args.port)
    waitress.serve(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
