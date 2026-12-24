"""What the loop and the parse process agree on."""

from typing import get_args

from slm_ocr_worker.parsing import Attempt


def test_an_attempt_ends_in_one_of_the_ways_the_breakdown_names() -> None:
    # C74: (a), (a), (b), (c), (d) a time-out, (d) the rest, and (f).
    assert [kind.__name__ for kind in get_args(Attempt)] == [
        "Parsed",
        "ParseFailed",
        "ResultTooLarge",
        "DocumentFault",
        "TimedOut",
        "Unanswered",
        "NotStarted",
    ]
