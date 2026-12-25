"""What each of the job store's users may and may not do (C98), checked with
``valkey-cli`` against a server with the users of ``users.acl.template``.

``ALLOWED`` holds, for each user, the commands it is granted, each in a form the
server answers without an error; ``REFUSED`` holds commands outside its rules,
a command it may not run or a key outside its patterns.
"""

import hashlib
import re
from collections.abc import Callable, Sequence

from slm_kube import kind_secrets

# Runs the lines of commands on one connection as a user, or as no user, and
# answers what valkey-cli prints.
Cli = Callable[[str | None, Sequence[str]], str]

_SCRIPT = "return 1"
_SHA = hashlib.sha1(_SCRIPT.encode(), usedforsecurity=False).hexdigest()
_ERROR = re.compile(r"^(ERR|NOPERM|NOAUTH|WRONGPASS|WRONGTYPE|NOGROUP|OOM)\b", re.M)
_DOCUMENT = "slm-ocr:job:acl:document"

ALLOWED: dict[str, list[list[str]]] = {
    "api": [
        ["PING"],
        ["UNWATCH"],
        ["CLIENT SETINFO LIB-NAME acl"],
        ["INFO memory"],
        [f"SET {_DOCUMENT} x EX 60"],
        [f"GET {_DOCUMENT}"],
        [f"DEL {_DOCUMENT}"],
        ["MULTI", "HSET slm-ocr:job:acl status queued", "EXEC"],
        ["HGETALL slm-ocr:job:acl"],
        ["EXPIRE slm-ocr:job:acl 60"],
        ["XADD slm-ocr:jobs * job_id acl"],
        ["XLEN slm-ocr:jobs"],
        ["XGROUP CREATE slm-ocr:jobs acl-check 0 MKSTREAM"],
        ["XINFO GROUPS slm-ocr:jobs"],
        ["XPENDING slm-ocr:jobs acl-check"],
        ["XLEN slm-ocr:jobs:dead"],
    ],
    "worker": [
        ["PING"],
        ["CLIENT SETINFO LIB-NAME acl"],
        [f"EVAL '{_SCRIPT}' 0"],
        [f"EVALSHA {_SHA} 0"],
        ["SET slm-ocr:job:acl:result x"],
        ["GET slm-ocr:job:acl:result"],
        ["TYPE slm-ocr:job:acl:result"],
        ["DEL slm-ocr:job:acl:result"],
        ["HSET slm-ocr:job:acl status running"],
        ["HGET slm-ocr:job:acl status"],
        ["EXPIRE slm-ocr:job:acl 60"],
        ["XADD slm-ocr:jobs * job_id acl"],
        ["XGROUP CREATE slm-ocr:jobs acl-worker 0 MKSTREAM"],
        ["XINFO GROUPS slm-ocr:jobs"],
        ["XREADGROUP GROUP acl-worker acl COUNT 1 STREAMS slm-ocr:jobs >"],
        ["XINFO CONSUMERS slm-ocr:jobs acl-worker"],
        ["XPENDING slm-ocr:jobs acl-worker"],
        ["XAUTOCLAIM slm-ocr:jobs acl-worker acl 0 0-0 COUNT 1"],
        ["XCLAIM slm-ocr:jobs acl-worker acl 0 0-1 JUSTID"],
        ["XRANGE slm-ocr:jobs - + COUNT 1"],
        ["XACK slm-ocr:jobs acl-worker 0-1"],
        ["XDEL slm-ocr:jobs 0-1"],
        ["XGROUP DELCONSUMER slm-ocr:jobs acl-worker acl"],
    ],
    "keda": [
        ["PING"],
        ["CLIENT SETINFO LIB-NAME acl"],
        ["XLEN slm-ocr:jobs"],
    ],
    "probe": [["PING"]],
    "inspect": [
        ["PING"],
        ["CLIENT SETINFO LIB-NAME acl"],
        ["INFO persistence"],
        ["EXISTS slm-ocr:job:acl"],
        ["TYPE slm-ocr:job:acl"],
        ["TTL slm-ocr:job:acl"],
        ["PTTL slm-ocr:job:acl"],
        [f"STRLEN {_DOCUMENT}"],
        [f"GET {_DOCUMENT}"],
        ["HGET slm-ocr:job:acl status"],
        ["HGETALL slm-ocr:job:acl"],
        ["XLEN slm-ocr:jobs"],
        ["XRANGE slm-ocr:jobs - + COUNT 1"],
        ["XREVRANGE slm-ocr:jobs + - COUNT 1"],
        ["XPENDING slm-ocr:jobs acl-check"],
        ["XINFO STREAM slm-ocr:jobs"],
        ["XINFO GROUPS slm-ocr:jobs"],
        ["XINFO CONSUMERS slm-ocr:jobs acl-check"],
        ["CONFIG GET appendonly"],
        ["ACL LOG 1"],
    ],
}

# Outside every user's commands.
_ALL_REFUSED = ["FLUSHALL", "CONFIG SET maxmemory 0", "KEYS *"]
REFUSED: dict[str, list[str]] = {
    "api": [
        *_ALL_REFUSED,
        "CONFIG GET appendonly",
        "XDEL slm-ocr:jobs 0-1",
        "GET other:key",
        "XADD slm-ocr:jobs:dead * job_id acl",
    ],
    "worker": [
        *_ALL_REFUSED,
        "CONFIG GET appendonly",
        "FLUSHDB",
        "SET other:key x",
    ],
    "keda": [
        *_ALL_REFUSED,
        "CONFIG GET appendonly",
        "XADD slm-ocr:jobs * job_id acl",
        "XLEN slm-ocr:jobs:dead",
    ],
    "probe": [*_ALL_REFUSED, "CONFIG GET appendonly", "XLEN slm-ocr:jobs"],
    "inspect": [
        *_ALL_REFUSED,
        "SET slm-ocr:job:acl x",
        "DEL slm-ocr:job:acl",
        "XDEL slm-ocr:jobs 0-1",
        "GET other:key",
    ],
}

# Takes what the checks leave in the job store out again, as the worker.
CLEAN_UP = (
    "EVAL \"for _, e in ipairs(redis.call('XRANGE', KEYS[1], '-', '+')) do "
    "if e[2][2] == 'acl' then redis.call('XDEL', KEYS[1], e[1]) end end "
    "redis.call('DEL', KEYS[2])\" 2 slm-ocr:jobs slm-ocr:job:acl"
)


def granted(user: str) -> set[str]:
    """The commands the template grants ``user``, as ``xgroup|create``."""
    for line in kind_secrets.TEMPLATE.read_text(encoding="utf-8").splitlines():
        words = line.split()
        if words[:2] == ["user", user]:
            return {word.removeprefix("+") for word in words if word.startswith("+")}
    raise LookupError(user)


def demonstrated(user: str) -> set[str]:
    """The commands that ``ALLOWED`` runs as ``user``, in the template's form."""
    found: set[str] = set()
    for lines in ALLOWED[user]:
        for line in lines:
            words = line.lower().split()
            container = words[0] in ("xinfo", "xgroup", "client", "config", "acl")
            found.add("|".join(words[:2]) if container else words[0])
    return found


def check_users(cli: Cli) -> None:
    """Every user can run each command it is granted, and is refused the
    others."""
    failures: list[str] = []
    for user, checks in ALLOWED.items():
        for lines in checks:
            answer = cli(user, lines)
            if _ERROR.search(answer):
                failures.append(f"{user} {lines}: {answer.strip()}")
    for user, commands in REFUSED.items():
        for command in commands:
            answer = cli(user, [command])
            if not answer.startswith("NOPERM"):
                failures.append(f"{user} was not refused {command}: {answer.strip()}")
    cli("worker", [CLEAN_UP])
    assert failures == []


def check_the_default_user_is_refused(cli: Cli) -> None:
    assert cli(None, ["PING"]).startswith("NOAUTH")
    assert cli(None, ["AUTH default anything"]).startswith("WRONGPASS")
