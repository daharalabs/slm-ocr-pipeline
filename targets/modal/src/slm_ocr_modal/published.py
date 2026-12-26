"""What may be written into a file that is published: a **result file** (C112)
and a **cold-start file** (C182).

Nothing secret is written: ``Secrets`` holds what one run keeps to itself, and
``refuse`` looks for it in every name and string of a file. Nothing that says
whose machine it was is written either. A file records the client's hardware and
operating system, the commit that ran and the command, with no absolute path.
"""

import base64
import os
import platform
import re
import shlex
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from shutil import which
from typing import Annotated, Self
from urllib.parse import parse_qsl, unquote, urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ValidationInfo,
    model_validator,
)

Text = Annotated[str, Field(min_length=1)]


def _is_none(value: object) -> bool:
    return value is None


# A field that the file leaves out when there is nothing to say.
def optional() -> None:
    return Field(default=None, exclude_if=_is_none)


class Part(BaseModel):
    """A part of a published file. It refuses a field it does not have, a value of
    another type, and a ``null`` in a file: an unknown is absent."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        allow_inf_nan=False,
        ser_json_inf_nan="constants",
        hide_input_in_errors=True,
    )

    # After validation: a validator that runs before would have the file read by
    # the looser rules for Python values.
    @model_validator(mode="after")
    def _no_null(self, info: ValidationInfo) -> Self:
        if info.mode == "json":
            nulls = [n for n in self.model_fields_set if getattr(self, n) is None]
            if nulls:
                raise ValueError(f"an unknown is absent, not null: {', '.join(nulls)}")
        return self


class Client(Part):
    """The hardware and operating system, and never the machine's name."""

    architecture: Text
    processor: Text | None = optional()
    operating_system: Text


_CPUINFO = Path("/proc/cpuinfo")


def _processor() -> str | None:
    if platform.system() == "Darwin":
        sysctl = which("sysctl")
        if sysctl is None:
            return None
        done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [sysctl, "-n", "machdep.cpu.brand_string"], capture_output=True, text=True
        )
        return done.stdout.strip() or None
    if not _CPUINFO.is_file():
        return None
    for line in _CPUINFO.read_text("utf-8").splitlines():
        name, _, value = line.partition(":")
        if name.strip() == "model name":
            return value.strip() or None
    return None


def client() -> Client:
    """The machine that sends the pages: its hardware and operating system, and
    never its name."""
    if platform.system() == "Darwin":
        system = f"macOS {platform.mac_ver()[0]}"
    else:
        system = f"{platform.system()} {platform.release()}"
    return Client(
        architecture=platform.machine(),
        processor=_processor(),
        operating_system=system,
    )


class UncommittedChangesError(Exception):
    """The tree a run would be made from has no commit that says what runs."""


# A file under results/ that a run has written and that is not committed yet, as
# git names it. It changes nothing of what runs, and committing it would change the
# commit, and with it the hash, under which a run being resumed counts.
_NEW_RESULT = re.compile(r'\?\? "?results/[^/]+/.+\.json"?')


def clean_commit(repository: Path) -> str:
    """The commit of ``repository``, whose tree has no uncommitted change but for
    result files not yet committed."""
    git = which("git")
    if git is None:
        raise UncommittedChangesError("git is not on PATH, so no commit is known")

    def answer(*arguments: str) -> str:
        done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [git, "-C", str(repository), *arguments],
            capture_output=True,
            text=True,
        )
        if done.returncode != 0:
            raise UncommittedChangesError(f"git failed: {done.stderr.strip()}")
        return done.stdout

    listed = answer("status", "--porcelain", "--untracked-files=all").splitlines()
    if changes := [line for line in listed if not _NEW_RESULT.fullmatch(line)]:
        raise UncommittedChangesError(
            "the tree has uncommitted changes, so no commit says what would run:\n"
            + "\n".join(changes)
        )
    return answer("rev-parse", "HEAD").strip()


class SecretFoundError(Exception):
    """A published file would have shown a secret of the run, or whose machine it
    ran on. It was not written."""


_REDACTED = "<redacted>"

# A query's value, or a host's first label, shorter than this is not taken for a
# secret on its own: a version, a flag, "api" or "engine" would be found
# everywhere.
_SHORTEST_SECRET_ALONE = 8


def _labels_of_host(host: str) -> list[str]:
    """The first label of ``host``, where it says whose engine it is."""
    first, dot, _ = host.partition(".")
    if not dot:
        return []
    if host.endswith(".modal.run"):
        # "<workspace>--<app>...": both say whose it is, however short.
        return [first, first.partition("--")[0]]
    return [first] if len(first) >= _SHORTEST_SECRET_ALONE else []


def _parts_of_url(url: str) -> list[str]:
    """The URL and each part of it that gives the engine or a credential away."""
    # Without the "//" a host would be read as a scheme.
    split = urlsplit(url if "//" in url else f"//{url}")
    host = split.hostname or ""
    userinfo, _, host_and_port = split.netloc.rpartition("@")
    password = unquote(split.password or "")
    # What a client sends a user and password as: "Basic <this>".
    sent = f"{unquote(split.username or '')}:{password}".encode()
    basic = base64.b64encode(sent).decode() if userinfo else ""
    encoded = [pair.partition("=")[2] for pair in split.query.split("&")]
    query_values = [
        value
        for value in (
            # As the URL has them, then decoded, with "+" as a space or as it is.
            *encoded,
            *map(unquote, encoded),
            *(value for _, value in parse_qsl(split.query)),
        )
        if len(value) >= _SHORTEST_SECRET_ALONE
    ]
    return [
        url,
        url.rstrip("/"),
        host_and_port,
        # A single label, such as "vllm", gives nothing away and is an ordinary
        # word.
        host if "." in host or ":" in host else "",
        *_labels_of_host(host),
        userinfo,
        split.password or "",
        password,
        basic,
        split.query,
        *query_values,
    ]


class Secrets:
    """What a run holds that nothing the harness writes may show: the engine's
    URL and its parts, and every request header's name and value."""

    def __init__(
        self,
        engine_url: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        found = _parts_of_url(engine_url) if engine_url else []
        for name, value in (headers or {}).items():
            # A value such as "Bearer <token>" also gives its token away alone.
            found += [name, value, value.rpartition(" ")[2]]
        # Longest first, so that a whole URL goes before the host inside it.
        secrets = sorted({s for s in found if s.strip()}, key=len, reverse=True)
        self._folded = tuple(secret.casefold() for secret in secrets)
        self._pattern = (
            re.compile("|".join(map(re.escape, secrets)), re.IGNORECASE)
            if secrets
            else None
        )

    def redact(self, text: str) -> str:
        """``text`` with every secret replaced, in whatever case it is."""
        return self._pattern.sub(_REDACTED, text) if self._pattern else text

    def appear_in(self, text: str) -> bool:
        folded = text.casefold()
        return any(secret in folded for secret in self._folded)


# A path into a user's home directory, on Windows, macOS or Linux, up to the end
# of the user's name. Only a Windows name can hold a space.
_HOME_PATH = re.compile(
    r"""(?i:[a-z]:[\\/]+users[\\/]+)"""
    r"""(?:[^\\/"'<>:|?*\r\n]+(?=[\\/])|[^\\/"'<>:|?*\s]+)"""
    r"""|(?:/Users/|/home/)[^\\/"'<>:\s]+"""
)

# A name a machine gives itself on its local network, which the host name the
# system reports need not be. "config.local.yaml" is a file, and not one.
_LOCAL_NETWORK_NAME = re.compile(
    r"(?<![\w.-])[A-Za-z0-9-]+\.local(?![\w-]|\.\w)", re.IGNORECASE
)

# Names a machine can have that name no one, and that are ordinary words.
_NAMES_OF_NO_ONE = frozenset({"localhost", "mac"})


class Machine:
    """What says whose machine a run was on: its home directory and its name."""

    def __init__(self, home: Path, host_name: str) -> None:
        # A home directory that is a root says nothing, and would be everywhere.
        self._home = (
            re.compile(re.escape(str(home)) + r"(?![\w-]|\.[\w-])", re.IGNORECASE)
            if home != home.parent
            else None
        )
        # "Name-MacBook.local" is also known as "Name-MacBook".
        names = [
            name
            for name in (host_name, host_name.partition(".")[0])
            if len(name) >= 3
            and not name.isdigit()
            and name.casefold() not in _NAMES_OF_NO_ONE
        ]
        self._names = (
            re.compile(
                rf"(?<![A-Za-z0-9-])(?:{'|'.join(map(re.escape, names))})"
                r"(?![A-Za-z0-9-])",
                re.IGNORECASE,
            )
            if names
            else None
        )

    def shorten(self, text: str) -> str:
        """``text`` with the home directory written as ``~``."""
        return self._home.sub("~", text) if self._home else text

    def redact(self, text: str) -> str:
        """``text`` without another home directory's path or the machine's name."""
        text = _LOCAL_NETWORK_NAME.sub(_REDACTED, _HOME_PATH.sub(_REDACTED, text))
        return self._names.sub(_REDACTED, text) if self._names else text

    def appears_in(self, text: str) -> bool:
        return self.redact(text) != text


def shortened(value: JsonValue, machine: Machine) -> JsonValue:
    """``value`` with the home directory written as ``~`` in every string."""
    if isinstance(value, str):
        return machine.shorten(value)
    if isinstance(value, dict):
        return {
            machine.shorten(key): shortened(child, machine)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [shortened(child, machine) for child in value]
    return value


def refuse(
    value: JsonValue, secrets: Secrets, machine: Machine, at: str = "file"
) -> None:
    """Raise ``SecretFoundError`` for a name or a string of ``value``, as it is
    before JSON escapes it, that holds a secret of the run, a home directory's
    path or the machine's name."""
    if isinstance(value, str):
        where = machine.redact(secrets.redact(at))
        if secrets.appear_in(value):
            raise SecretFoundError(
                f"a secret of the run appears at {where}; nothing was written"
            )
        if machine.appears_in(value):
            raise SecretFoundError(
                f"a home directory or the machine's name appears at {where}; "
                "nothing was written"
            )
    if isinstance(value, dict):
        for key, child in value.items():
            refuse(key, secrets, machine, f"{at}.{key}")
            refuse(child, secrets, machine, f"{at}.{key}")
    if isinstance(value, list):
        for index, child in enumerate(value):
            refuse(child, secrets, machine, f"{at}.{index}")


def _recorded_word(word: str, repository: Path) -> str:
    option, equals, value = word.partition("=")
    if not (option.startswith("--") and equals):
        option, equals, value = "", "", word
    path = Path(value)
    if not path.is_absolute():
        return word
    path, root = path.resolve(), repository.resolve()
    written = (
        path.relative_to(root).as_posix()
        if path.is_relative_to(root)
        else f"<elsewhere>/{path.name}"
    )
    return f"{option}{equals}{written}"


def recorded_command(words: Sequence[str], repository: Path) -> str:
    """The command line ``words`` as a run records it, in a result file that is
    public. An absolute path, alone or as ``--option=<path>``, is written from
    ``repository``, or, outside it, as ``<elsewhere>/`` and its last name. A
    relative path stays as typed."""
    return shlex.join(_recorded_word(word, repository) for word in words)


def write_atomically(path: Path, content: str) -> None:
    """Put ``content`` at ``path`` whole, or leave what was there."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as written:
            written.write(content)
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)
