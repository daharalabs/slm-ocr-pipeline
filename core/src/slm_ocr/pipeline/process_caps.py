"""How a process that handles a **document** caps itself before it reads it.

The **checker** (``check_document``) and the worker's **parse process** both do,
so that no document can take more of the host than a cap, and a crash leaves no
copy of it in a core dump.
"""

import ctypes
import signal
import sys

# PR_SET_DUMPABLE of <linux/prctl.h>.
_PR_SET_DUMPABLE = 4


def prctl(option: int, value: int) -> None:
    """Linux's ``prctl(2)`` with one argument, or ``OSError``."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(option, value, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), f"prctl({option}, {value}) failed")


def _make_undumpable() -> None:
    """Have the kernel write no core dump of this process, neither to a file nor
    to the program that ``core_pattern`` may name, which a limit of 0 on the
    size of a core file does not stop."""
    try:
        prctl(_PR_SET_DUMPABLE, 0)
    except OSError as error:
        raise OSError(error.errno, "prctl(PR_SET_DUMPABLE, 0) failed") from None


def cap(cpu_seconds: int, address_space: int) -> None:
    """Cap what this process may use, for the rest of its life: core files at
    size 0, its CPU time at ``cpu_seconds`` and, on Linux, its address space at
    ``address_space`` bytes, and no core dump at all.

    No limit is raised over one the process already has.
    """
    if sys.platform == "win32":
        return  # Windows, a development platform only, has none of these limits.
    import resource  # Not there on Windows.

    def lower(kind: int, limit: int, margin: int = 0) -> None:
        """Set the soft limit of ``kind`` to ``limit`` and the hard one
        ``margin`` above it, raising neither over one the process already has."""
        soft, hard = resource.getrlimit(kind)
        if soft != resource.RLIM_INFINITY:
            limit = min(limit, soft)
        above = limit + margin
        if hard != resource.RLIM_INFINITY:
            limit = min(limit, max(hard - margin, 0))
            above = min(limit + margin, hard)
        resource.setrlimit(kind, (limit, above))

    # A crash must not leave the document on disk in a core dump.
    lower(resource.RLIMIT_CORE, 0)
    # The soft limit below the hard one, so that this cap ends the process with
    # SIGXCPU and not with SIGKILL, which is also how an out-of-memory killer
    # ends one: only the first is put down to the work on the document. SIGXCPU
    # may have been inherited as ignored.
    signal.signal(signal.SIGXCPU, signal.SIG_DFL)
    lower(resource.RLIMIT_CPU, cpu_seconds, margin=1)
    if sys.platform == "linux":
        _make_undumpable()
        lower(resource.RLIMIT_AS, address_space)  # macOS refuses this cap.
