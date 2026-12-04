"""Run a configured preprocessor or workflow."""
import argparse
import json
import logging
from time import perf_counter
from factor_compose import run
from factor_compose.util import summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--resume", metavar="auto|RUN_ID")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")
    started = perf_counter()
    logging.info("Starting configuration: %s", args.config)
    try:
        result = run(args.config, resume=args.resume)
    except KeyboardInterrupt:
        logging.warning("Cancelled | elapsed=%.1fs", perf_counter() - started)
        return 130
    except Exception:
        logging.exception("Failed | elapsed=%.1fs", perf_counter() - started)
        return 1
    logging.info("Completed | elapsed=%.1fs", perf_counter() - started)
    print(json.dumps(summary(result), indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
