"""Run the stand-in worker: ``just standin-worker``."""

import argparse
import logging

from slm_ocr_contract.outcomes import add_outcome_options
from slm_ocr_contract.standin.worker import StandinWorker


def _whole_seconds(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(
            f"not a whole number of seconds from 1: {text!r}"
        )
    return int(text)


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--redis-url",
        default="redis://127.0.0.1:16379",
        metavar="URL",
        help="The job store's server, as API_REDIS_URL (default: %(default)s).",
    )
    add_outcome_options(parser)
    parser.add_argument(
        "--key-prefix",
        default="slm-ocr",
        metavar="PREFIX",
        help="The start of every key, as API_KEY_PREFIX (default: %(default)s).",
    )
    parser.add_argument(
        "--job-ttl",
        type=_whole_seconds,
        default=86400,
        metavar="SECONDS",
        help="How long a finished job is kept, as API_JOB_TTL (default: %(default)s).",
    )
    options = parser.parse_args(arguments)
    logging.basicConfig(format="%(asctime)s %(message)s", level=logging.INFO)
    with StandinWorker(
        options.redis_url,
        outcome=options.outcome,
        delay_before_running=options.delay_before_running,
        delay_before_end=options.delay_before_end,
        job_ttl=options.job_ttl,
        key_prefix=options.key_prefix,
    ) as worker:
        try:
            worker.run()
        except KeyboardInterrupt:
            logging.getLogger(__name__).info("stopped")


if __name__ == "__main__":
    main()
