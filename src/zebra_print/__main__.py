from __future__ import annotations

import argparse
import logging
import signal

from zebra_print.app import run


def _terminate(_signum, _frame) -> None:
    raise KeyboardInterrupt


def main() -> None:
    parser = argparse.ArgumentParser(description="Local GUI for Zebra network printing")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, _terminate)
    run(args.host, args.port)


if __name__ == "__main__":
    main()
