"""How a **job** reaches the function that parses it, and what is known of that
call afterwards (C173).

The job's state is its record's, written by the parse. The call is asked about
only as a backstop, for an ending that could not be recorded.
"""

from typing import Protocol


class Delivery(Protocol):
    """Its methods are called from threads, several at once."""

    def spawn(self, job_id: str) -> str:
        """Starts the parse of a job, and answers the ID of the call. Raises when
        it cannot; the parse may then start all the same."""
        ...

    def call_ended(self, call_id: str) -> bool:
        """Whether the call has ended, however it did, so that nothing of it can
        write its job again. Raises when that cannot be told."""
        ...

    def unfinished(self) -> int:
        """The jobs waiting or running."""
        ...
