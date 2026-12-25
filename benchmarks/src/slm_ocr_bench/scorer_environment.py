"""Running an official scorer's commands in an environment of its own (C113).

A scorer and its dependencies are never imported here: a driver of the project's
runs inside the scorer's uv project, is given no variable of the harness's but
those named, and answers in a file.
"""

import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

# The variables passed on to a scorer's commands, besides the locale's: no
# others, so that no credential reaches third-party code and none of a scorer's
# own settings changes what it measures.
_PASSED = ("PATH", "LANG", "TMPDIR")


class ScoringError(Exception):
    """The predictions could not be scored."""


# Runs a command with an environment, writes its output to a log, and returns
# what it wrote on standard output.
Execute = Callable[[Sequence[str], Mapping[str, str], Path], str]


def execute(command: Sequence[str], environment: Mapping[str, str], log: Path) -> str:
    """``command``, which has to succeed."""
    try:
        done = subprocess.run(  # noqa: S603 - a list, no shell
            list(command), env=dict(environment), capture_output=True, text=True
        )
    except OSError as error:
        raise ScoringError(f"cannot run {command[0]}: {error}") from error
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as written:
        written.write(f"$ {' '.join(command)}\n{done.stdout}{done.stderr}")
    if done.returncode != 0:
        raise ScoringError(
            f"{command[0]} exited {done.returncode}; its output is in {log}"
        )
    return done.stdout


def passed_on(environ: Mapping[str, str], *more: str) -> dict[str, str]:
    """The variables of ``environ`` a scorer's command gets."""
    return {
        name: value
        for name, value in environ.items()
        if name in (*_PASSED, *more) or name.startswith("LC_")
    }


def uv_directories(environ: Mapping[str, str]) -> dict[str, str]:
    """Where uv keeps its cache and its interpreters, which it would otherwise
    look for in the home directory it is given."""
    home = Path(environ.get("HOME") or Path.home())
    cache = Path(environ.get("XDG_CACHE_HOME") or home / ".cache")
    data = Path(environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    return {
        "UV_CACHE_DIR": environ.get("UV_CACHE_DIR") or str(cache / "uv"),
        "UV_PYTHON_INSTALL_DIR": environ.get("UV_PYTHON_INSTALL_DIR")
        or str(data / "uv" / "python"),
    }


def driver_command(project: Path, arguments: Sequence[str]) -> list[str]:
    """The command that runs the driver of the uv project ``project``."""
    return [
        "uv",
        "run",
        "--project",
        str(project),
        "--locked",
        "python",
        str(project / "driver.py"),
        *arguments,
    ]
