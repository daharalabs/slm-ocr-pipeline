"""The job store's Secrets on kind (C98): a random password for each user, in
files that git ignores and the kind overlay's ``secretGenerator`` reads, and the
ACL file made from ``base/users.acl.template``, which holds only their SHA-256s.

Passwords already written are kept, so running it again only rebuilds the files
made from them.
"""

import hashlib
import secrets
from pathlib import Path
from string import Template

from slm_kube import DEPLOY, OVERLAYS

DIRECTORY = OVERLAYS / "kind" / "secrets"
TEMPLATE = DEPLOY / "kubernetes" / "base" / "users.acl.template"
# The users of the template that have a password, one per program (C98).
USERS = ("api", "worker", "keda", "probe", "inspect")
_ADDRESS = "valkey:6379/0"


def users_acl(passwords: dict[str, str]) -> str:
    """The template with each user's password as its SHA-256. The template's
    comments are left out, as an ACL file takes none."""
    lines = [
        line
        for line in TEMPLATE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    hashes = {
        user: hashlib.sha256(password.encode()).hexdigest()
        for user, password in passwords.items()
    }
    return Template("\n".join(lines) + "\n").substitute(hashes)


def _made_from(passwords: dict[str, str]) -> dict[str, str]:
    """The files that the passwords alone give."""
    return {
        "users.acl": users_acl(passwords),
        "api-redis.url": f"redis://api:{passwords['api']}@{_ADDRESS}",
        "worker-redis.url": f"redis://worker:{passwords['worker']}@{_ADDRESS}",
        "keda.username": "keda",
    }


def _password_file(directory: Path, user: str) -> Path:
    return directory / f"{user}.password"


def _write(path: Path, text: str) -> None:
    # Readable by its owner alone, and with no newline, which would become part
    # of the password.
    path.touch(mode=0o600)
    path.write_text(text, encoding="utf-8", newline="\n")


def password(user: str, directory: Path = DIRECTORY) -> str:
    return _password_file(directory, user).read_text(encoding="utf-8")


def write(directory: Path = DIRECTORY) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for user in USERS:
        if not _password_file(directory, user).is_file():
            _write(_password_file(directory, user), secrets.token_hex(32))
    passwords = {user: password(user, directory) for user in USERS}
    for name, text in _made_from(passwords).items():
        _write(directory / name, text)


def problem(directory: Path = DIRECTORY) -> str | None:
    """Why the files cannot be deployed, or ``None``: one is missing, or is not
    what the passwords and the template give now."""
    missing = [u for u in USERS if not _password_file(directory, u).is_file()]
    if not missing:
        passwords = {user: password(user, directory) for user in USERS}
        stale = [
            name
            for name, text in _made_from(passwords).items()
            if not (directory / name).is_file()
            or (directory / name).read_text(encoding="utf-8") != text
        ]
        if not stale:
            return None
        return f"{', '.join(stale)} in {directory} are missing or out of date"
    return f"the job store's passwords are not in {directory}"
