"""``just kind-measure``: what the job store costs on kind, for
``docs/kubernetes.md``. It needs ``just kind-up`` and ``just kind-deploy``.

- **A submission's latency** with ``appendfsync always`` and ``everysec``, as the
  API's writes, run as the user ``api`` from a pod of the cluster with
  ``valkey-benchmark``, one client: ``SET`` of the document, then the record and
  the stream entry in one ``MULTI``/``EXEC``, the two round trips a submission
  makes.
- **The server's memory and the volume's use during rewrites** of the
  append-only file, with the server filled to near its ``maxmemory`` and
  documents overwritten while it rewrites. The claim must hold the volume's peak
  (C97), and the run fails if it does not.

It empties the job store before and after, and pauses KEDA's scaling, with no
worker or engine, while it measures.
"""

import json
import platform
import re
import statistics
import subprocess
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from slm_kube import (
    NAMESPACE,
    OVERLAYS,
    cluster,
    kind_secrets,
    manifests,
    scaling,
    tools,
)

BENCH = "job-store-bench"
# Submissions per setting and document size, in two rounds of alternating order.
_SUBMISSIONS = 1000
_ROUNDS = 2
_SIZES = {"100 KiB": 100 * 1024, "1 MiB": 1024 * 1024}
# A submission's second round trip: the job's record and its stream entry in one
# MULTI/EXEC. valkey-benchmark takes ";" between commands and counts each of
# them towards -n.
_RECORD_AND_ENTRY = (
    "MULTI",
    ";",
    "HSET",
    "slm-ocr:job:measure-__rand_1st__",
    "status",
    "queued",
    "created_at",
    "2026-12-25T00:00:00.000Z",
    ";",
    "EXPIRE",
    "slm-ocr:job:measure-__rand_1st__",
    "600",
    ";",
    "XADD",
    "slm-ocr:jobs",
    "*",
    "job_id",
    "measure-__rand_1st__",
    ";",
    "EXEC",
)
# Documents of just under 1 MiB, which the server's allocator keeps in 1 MiB, and
# enough keys of them to fill the server to near its maxmemory.
_LOAD_SIZE = 1048500
_LOAD_KEYS = 440
_LOAD_CLIENTS = 8
# Rewrites to see once the server is full.
_REWRITES = 4
# Overwrites in MiB/s; None is as fast as the server takes them.
_RATES = (25, 50, 100, None)
# Up to this rate the run fails if the volume's peak passes its claim: several
# times what the job store is written at, a document and a result for each job
# the workers finish, and low enough that a slow disk does not fail the run by
# chance (docs/kubernetes.md, "Sizing").
_HELD_RATE = 25
# Samples the server's memory and volume every 0.1 s until its input closes.
_SAMPLER = """
while true; do
  echo "$(cat /sys/fs/cgroup/memory.current)" \
    "$(awk '$1 == "anon" {print $2}' /sys/fs/cgroup/memory.stat)" \
    "$(du --summarize --block-size=1 /data 2>/dev/null | cut -f1)" \
    "$(awk '/^VmRSS|^VmHWM/ {printf "%s ", $2 * 1024}' /proc/1/status)"
  read -r -t 0.1
  [ $? -gt 128 ] || break
done
"""


def _say(text: str) -> None:
    print(text, flush=True)


def _cli(user: str, *command: str) -> str:
    """One command in the server's pod, as ``user``."""
    ran = cluster.kubectl(
        "exec",
        "--namespace",
        NAMESPACE,
        "valkey-0",
        "--",
        "env",
        f"VALKEYCLI_AUTH={kind_secrets.password(user)}",
        "valkey-cli",
        "-e",
        "--user",
        user,
        *command,
    )
    return ran.stdout


def _info(section: str) -> dict[str, str]:
    return dict(
        line.strip().split(":", 1)
        for line in _cli("inspect", "INFO", section).splitlines()
        if ":" in line
    )


def _ready() -> None:
    """Wait for the server's new pod, and until the Service reaches it: a
    rollout's status can be stale just after a scale."""
    pod = ["pod/valkey-0", "--namespace", NAMESPACE, "--timeout=300s"]
    cluster.kubectl("wait", *pod, "--for=create")
    cluster.kubectl("wait", *pod, "--for=condition=Ready")
    deadline = time.monotonic() + 60
    while not _reachable():
        if time.monotonic() > deadline:
            raise TimeoutError("the Service does not reach the job store")
        time.sleep(0.5)


def _reachable() -> bool:
    ran = cluster.kubectl(
        "exec",
        "--namespace",
        NAMESPACE,
        BENCH,
        "--",
        "valkey-cli",
        "-h",
        "valkey",
        "PING",
        check=False,
    )
    # Unauthenticated, so an answer at all is the server's.
    return "NOAUTH" in ran.stdout + ran.stderr


def _restart() -> None:
    cluster.kubectl(
        "delete", "pod", "valkey-0", "--namespace", NAMESPACE, "--wait=true"
    )
    _ready()


def _empty() -> None:
    """A job store with nothing in it: its volume claim made anew."""
    scale = ["scale", "statefulset/valkey", "--namespace", NAMESPACE]
    cluster.kubectl(*scale, "--replicas=0")
    cluster.kubectl("wait", "pod/valkey-0", "--namespace", NAMESPACE, "--for=delete")
    cluster.kubectl(
        "delete", "pvc", "data-valkey-0", "--namespace", NAMESPACE, "--wait=true"
    )
    cluster.kubectl(*scale, "--replicas=1")
    _ready()


@contextmanager
def workers_stopped() -> Generator[None]:
    """No worker while the job store is measured, so that none takes the entries
    the measurement counts. Those entries count in ``XLEN``, which KEDA scales
    on, so its scaling is paused at no replicas, the engine's too."""
    with scaling.paused(replicas=0):
        cluster.kubectl(
            "wait",
            "pod",
            "--namespace",
            NAMESPACE,
            "--selector",
            "app.kubernetes.io/name in (worker, engine)",
            "--for=delete",
            "--timeout=120s",
        )
        yield


def _configuration() -> tuple[str, str]:
    """The name of the server's ConfigMap and its ``valkey.conf``."""
    volumes = cluster.kubectl(
        "get",
        "statefulset",
        "valkey",
        "--namespace",
        NAMESPACE,
        "--output",
        "jsonpath={.spec.template.spec.volumes[?(@.name=='config')].configMap.name}",
    ).stdout
    text = cluster.kubectl(
        "get",
        "configmap",
        volumes,
        "--namespace",
        NAMESPACE,
        "--output",
        r"jsonpath={.data.valkey\.conf}",
    ).stdout
    return volumes, text


def _configure(name: str, text: str) -> None:
    cluster.kubectl(
        "patch",
        "configmap",
        name,
        "--namespace",
        NAMESPACE,
        "--type=merge",
        "--patch",
        json.dumps({"data": {"valkey.conf": text}}),
    )


def bench_policies() -> list[manifests.Object]:
    """What lets the benchmark's pod reach the job store, past the stack's
    default-deny policies, which name no such pod."""
    bench = {"matchLabels": {"app.kubernetes.io/name": BENCH}}
    valkey = {"matchLabels": {"app.kubernetes.io/name": "valkey"}}
    ports = [{"port": 6379}]

    def policy(name: str, **spec: object) -> manifests.Object:
        return {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": name, "namespace": NAMESPACE},
            "spec": spec,
        }

    return [
        policy(
            BENCH,
            podSelector=bench,
            policyTypes=["Egress"],
            egress=[{"to": [{"podSelector": valkey}], "ports": ports}],
        ),
        policy(
            f"{BENCH}-to-the-job-store",
            podSelector=valkey,
            policyTypes=["Ingress"],
            ingress=[{"from": [{"podSelector": bench}], "ports": ports}],
        ),
    ]


@contextmanager
def _bench_pod(image: str) -> Generator[None]:
    """A pod of the server's image, from which ``valkey-benchmark`` reaches the
    server through its Service, as the API does."""
    security = {
        "runAsNonRoot": True,
        "runAsUser": 999,
        "runAsGroup": 999,
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "readOnlyRootFilesystem": True,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    manifest = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": BENCH,
            "namespace": NAMESPACE,
            "labels": {"app.kubernetes.io/name": BENCH},
        },
        "spec": {
            "automountServiceAccountToken": False,
            "restartPolicy": "Never",
            "terminationGracePeriodSeconds": 1,
            "nodeSelector": {"slm-ocr.dev/pool": "cpu"},
            "containers": [
                {
                    "name": "bench",
                    "image": image,
                    "command": ["sleep", "3600"],
                    "securityContext": security,
                }
            ],
        },
    }
    applied = {
        "apiVersion": "v1",
        "kind": "List",
        "items": [*bench_policies(), manifest],
    }
    cluster.kubectl("apply", "--filename=-", stdin=json.dumps(applied))
    try:
        cluster.kubectl(
            "wait",
            f"pod/{BENCH}",
            "--namespace",
            NAMESPACE,
            "--for=condition=Ready",
            "--timeout=300s",
        )
        yield
    finally:
        cluster.kubectl(
            "delete", "--filename=-", "--ignore-not-found", stdin=json.dumps(applied)
        )


def _benchmark(*arguments: str) -> str:
    """``valkey-benchmark`` against the server as ``api``."""
    password = kind_secrets.password("api")
    ran = cluster.kubectl(
        "exec",
        "--namespace",
        NAMESPACE,
        BENCH,
        "--",
        "valkey-benchmark",
        "-h",
        "valkey",
        "--user",
        "api",
        "-a",
        password,
        "--precision",
        "3",
        *arguments,
        check=False,
        timeout=900,
    )
    output = ran.stdout + ran.stderr
    if ran.returncode != 0 or "Error from server" in output:
        # Without the command, which holds the password.
        raise RuntimeError(f"valkey-benchmark {' '.join(arguments)}:\n{output}")
    return ran.stdout


@dataclass(frozen=True)
class Latency:
    """A distribution in milliseconds, as ``valkey-benchmark`` sums it up."""

    p50: float
    p95: float
    p99: float
    max: float

    @classmethod
    def parse(cls, output: str) -> "Latency":
        found = re.search(
            r"latency summary \(msec\):\s*\n(?P<names>[^\n]+)\n(?P<values>[^\n]+)",
            output,
        )
        if not found:
            raise ValueError(f"no latency summary in:\n{output}")
        values = dict(
            zip(
                found["names"].split(), map(float, found["values"].split()), strict=True
            )
        )
        return cls(values["p50"], values["p95"], values["p99"], values["max"])


def submission(size: int) -> tuple[Latency, Latency]:
    """The latency of each of a submission's two round trips, over one round's
    submissions to a job store that holds no job yet."""
    submissions = _SUBMISSIONS // _ROUNDS
    # Documents of 100 keys, so that they stay within maxmemory.
    document = _benchmark(
        "-c",
        "1",
        "-n",
        str(submissions),
        "-r",
        "100",
        "-d",
        str(size),
        "SET",
        "slm-ocr:job:__rand_int__:document",
        "__data__",
        "EX",
        "600",
    )
    queued = _benchmark(
        "-c",
        "1",
        "-n",
        str(submissions * (_RECORD_AND_ENTRY.count(";") + 1)),
        "-r",
        "1000000000",
        *_RECORD_AND_ENTRY,
    )
    # The stream has an entry for each transaction that ran.
    entries = int(_cli("inspect", "XLEN", "slm-ocr:jobs"))
    if entries != submissions:
        raise RuntimeError(f"the round queued {entries} jobs, not {submissions}")
    return Latency.parse(document), Latency.parse(queued)


def _latencies() -> None:
    name, original = _configuration()
    results: dict[tuple[str, str], list[tuple[Latency, Latency]]] = {}
    try:
        for round_ in range(_ROUNDS):
            settings = ["always", "everysec"]
            for setting in settings if round_ % 2 == 0 else settings[::-1]:
                _configure(
                    name,
                    original.replace("appendfsync always", f"appendfsync {setting}"),
                )
                for label, size in _SIZES.items():
                    # Fresh for each, so that neither inherits the other's file
                    # and the documents stay within maxmemory.
                    _empty()
                    found = _cli("inspect", "CONFIG", "GET", "appendfsync").split()
                    if found != ["appendfsync", setting]:
                        raise RuntimeError(f"the server has {found}, not {setting}")
                    results.setdefault((setting, label), []).append(submission(size))
    finally:
        _configure(name, original)
        _restart()
    _say("")
    _say(
        f"A submission's latency, {_SUBMISSIONS} per row, one client, "
        "milliseconds, the mean of the rounds' percentiles:"
    )
    _say("| appendfsync | document | round trip | p50 | p95 | p99 | max |")
    _say("|---|---|---|---|---|---|---|")
    for (setting, label), rounds in sorted(results.items()):
        for index, trip in enumerate(("SET document", "MULTI record, entry")):
            found = [r[index] for r in rounds]
            values = [
                statistics.fmean(getattr(f, field) for f in found)
                for field in ("p50", "p95", "p99")
            ] + [max(f.max for f in found)]
            _say(
                f"| {setting} | {label} | {trip} | "
                + " | ".join(f"{v:.2f}" for v in values)
                + " |"
            )


@dataclass
class Peaks:
    """The most of each sample."""

    cgroup: int = 0
    anonymous: int = 0
    volume: int = 0
    resident: int = 0
    resident_high_water: int = 0

    def add(self, line: str) -> None:
        values = [int(v) for v in line.split()]
        if len(values) != 5:
            return
        current, anon, volume, high_water, resident = values
        self.cgroup = max(self.cgroup, current)
        self.anonymous = max(self.anonymous, anon)
        self.volume = max(self.volume, volume)
        self.resident = max(self.resident, resident)
        self.resident_high_water = max(self.resident_high_water, high_water)


def _rewrites() -> int:
    return int(_info("persistence")["aof_rewrites"])


def _load(requests: int, rate: int | None, *, sequential: bool = False) -> None:
    """``requests`` SETs of documents of ``_LOAD_SIZE``, at ``rate`` a second or
    as fast as they go; ``sequential`` ones write each key once, to fill."""
    _benchmark(
        "-c",
        str(_LOAD_CLIENTS),
        "-n",
        str(requests),
        "-r",
        str(_LOAD_KEYS),
        "-d",
        str(_LOAD_SIZE),
        *([] if rate is None else ["--rps", str(rate)]),
        *(["--sequential"] if sequential else []),
        "-q",
        "SET",
        "slm-ocr:job:__rand_int__:document",
        "__data__",
    )


@dataclass(frozen=True)
class Run:
    """One run of rewrites under writes at ``rate`` MiB/s, ``None`` for as fast
    as the server takes them."""

    rate: int | None
    peaks: Peaks
    memory_peak: int
    used: int
    written: int
    seconds: float
    rewrites: int
    rewrite_seconds: str
    copy_on_write: int


def _under_writes(rate: int | None) -> Run:
    _empty()
    with tempfile.TemporaryDirectory() as directory:
        samples = Path(directory) / "samples"
        with samples.open("w", encoding="utf-8") as sink:
            sampler = subprocess.Popen(  # noqa: S603 - no shell
                [
                    str(tools.kubectl()),
                    "--kubeconfig",
                    str(cluster.KUBECONFIG),
                    "--context",
                    cluster.CONTEXT,
                    "exec",
                    "--stdin",
                    "--namespace",
                    NAMESPACE,
                    "valkey-0",
                    "--",
                    "bash",
                    "-c",
                    _SAMPLER,
                ],
                stdin=subprocess.PIPE,
                stdout=sink,
                text=True,
            )
            try:
                _load(_LOAD_KEYS, rate, sequential=True)
                used = int(_info("memory")["used_memory"])
                full_at = _rewrites()
                began = time.monotonic()
                writes = 0
                while _rewrites() < full_at + _REWRITES and writes < 30 * _LOAD_KEYS:
                    _load(_LOAD_KEYS, rate)
                    writes += _LOAD_KEYS
                seconds = time.monotonic() - began
                persistence = _info("persistence")
            finally:
                if sampler.stdin is not None:
                    sampler.stdin.write("\n")
                    sampler.stdin.close()
                sampler.wait(timeout=60)
        peaks = Peaks()
        for line in samples.read_text(encoding="utf-8").splitlines():
            peaks.add(line)
    return Run(
        rate=rate,
        peaks=peaks,
        memory_peak=_cli_file("/sys/fs/cgroup/memory.peak"),
        used=used,
        written=writes * _LOAD_SIZE,
        seconds=seconds,
        rewrites=int(persistence["aof_rewrites"]) - full_at,
        rewrite_seconds=persistence["aof_last_rewrite_time_sec"],
        copy_on_write=int(persistence["aof_last_cow_size"]),
    )


def _memory_and_volume(maxmemory: int, claim: int) -> None:
    mib = 1024**2
    runs = [_under_writes(rate) for rate in _RATES]
    _say("")
    _say(
        f"Rewrites under writes: maxmemory {maxmemory // mib} MiB, filled with "
        f"{_LOAD_KEYS} documents of {_LOAD_SIZE} bytes, which {_LOAD_CLIENTS} "
        f"clients then overwrite at random until {_REWRITES} rewrites have run; "
        "peaks from samples 0.1 s apart and the container's memory.peak, as "
        "multiples of maxmemory. The claim is "
        f"{claim / maxmemory:.0f} x maxmemory."
    )
    _say(
        "| writes | used_memory | rewrites, the last's seconds and copy-on-write "
        "| VmHWM | anonymous memory | memory.peak | volume |"
    )
    _say("|---|---|---|---|---|---|---|")
    for run in runs:
        rate = "as fast as they go" if run.rate is None else f"{run.rate} MiB/s"
        _say(
            f"| {rate} ({run.written / mib / run.seconds:.0f} MiB/s measured) "
            f"| {run.used / maxmemory:.2f} | {run.rewrites}, "
            f"{run.rewrite_seconds} s, {run.copy_on_write // mib} MiB "
            f"| {run.peaks.resident_high_water / maxmemory:.2f} "
            f"| {run.peaks.anonymous / maxmemory:.2f} "
            f"| {run.memory_peak / maxmemory:.2f} "
            f"| {run.peaks.volume / maxmemory:.2f} |"
        )
    anonymous = max(run.peaks.anonymous for run in runs)
    _say(
        f"Largest anonymous memory: {anonymous // mib} MiB, "
        f"{anonymous / maxmemory:.2f} x maxmemory."
    )
    for run in runs:
        if run.rewrites < 1:
            raise RuntimeError(f"no rewrite ran once full at {run.rate}")
        if run.rate is not None and run.rate <= _HELD_RATE and run.peaks.volume > claim:
            raise RuntimeError(
                f"at {run.rate} MiB/s the volume's peak, {run.peaks.volume} bytes, "
                f"is over its claim of {claim}"
            )


def _cli_file(path: str) -> int:
    ran = cluster.kubectl(
        "exec", "--namespace", NAMESPACE, "valkey-0", "--", "cat", path
    )
    return int(ran.stdout)


def _environment() -> None:
    nodes = cluster.kubectl(
        "get",
        "nodes",
        "--output",
        "jsonpath={.items[0].status.nodeInfo.kubeletVersion} "
        "{.items[0].status.nodeInfo.containerRuntimeVersion} "
        "{.items[0].status.nodeInfo.kernelVersion}",
    ).stdout
    docker = cluster.registries.docker(
        "info",
        "--format",
        "Docker {{.ServerVersion}}, {{.NCPU}} CPUs, {{.MemTotal}} bytes, "
        "{{.OperatingSystem}}, {{.DriverStatus}}",
    )
    _say(f"Host: {platform.platform()}; {docker}")
    _say(f"Nodes: {nodes}; Valkey {_info('server')['valkey_version']}")


def measure() -> None:
    overlay = manifests.render(OVERLAYS / "kind", str(tools.kubectl()))
    maxmemory = manifests.valkey_bytes(overlay.valkey_settings()["maxmemory"])
    statefulset = overlay.one("StatefulSet", "valkey")["spec"]
    claim = manifests.quantity_bytes(
        statefulset["volumeClaimTemplates"][0]["spec"]["resources"]["requests"][
            "storage"
        ]
    )
    image = statefulset["template"]["spec"]["containers"][0]["image"]
    _environment()
    with workers_stopped(), _bench_pod(image):
        try:
            _memory_and_volume(maxmemory, claim)
            _latencies()
        finally:
            _empty()
