"""How a process that handles a **document** caps itself before it reads it.

The **checker** (``check_document``) and the worker's **parse process** both do,
so that no document can take more of the host than a cap, a crash leaves no
copy of it in a core dump and, on Linux, a kernel that runs out of memory kills
this process before the one that started it.
"""

import contextlib
import ctypes
import signal
import sys
from pathlib import Path

# PR_SET_DUMPABLE of <linux/prctl.h>.
_PR_SET_DUMPABLE = 4

# The score by which the kernel chooses what to kill when memory runs out, and
# the most it can be: above any that a container's processes are given.
_OOM_SCORE_ADJ = Path("/proc/self/oom_score_adj")
_OOM_SCORE = 1000


def prctl(option: int, value: int) -> None:
    """Linux's ``prctl(2)`` with one argument, or ``OSError``."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(option, value, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), f"prctl({option}, {value}) failed")


def _raise_oom_score() -> None:
    """Have the kernel kill this process first when its container is at its
    memory limit, so that the API or the worker that started it goes on (C103).

    A defence in depth: a system that refuses it is no reason to refuse the
    document.
    """
    with contextlib.suppress(OSError):
        _OOM_SCORE_ADJ.write_text(str(_OOM_SCORE))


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
    ``address_space`` bytes, no core dump at all, and itself the first the kernel
    kills for want of memory.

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
        # Before the process is made undumpable, after which its files in /proc
        # are root's, and the score no longer its own to write.
        _raise_oom_score()
        _make_undumpable()
        lower(resource.RLIMIT_AS, address_space)  # macOS refuses this cap.
