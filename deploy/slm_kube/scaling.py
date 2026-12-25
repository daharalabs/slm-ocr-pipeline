"""KEDA's scaling of the worker and the engine, paused for whatever sets their
replicas itself: the measurements and the tests that scale by hand."""

from collections.abc import Generator
from contextlib import contextmanager

from slm_kube import NAMESPACE, SCALED, cluster

_IN = f"--namespace={NAMESPACE}"
_OBJECTS = [f"scaledobject/{name}" for name in SCALED]
# The autoscalers KEDA makes for them.
_AUTOSCALERS = [f"hpa/keda-hpa-{name}" for name in SCALED]


def _wait(*arguments: str) -> None:
    cluster.kubectl("wait", *arguments, _IN, "--timeout=120s")


def _annotate(annotation: str) -> None:
    for scaled in _OBJECTS:
        cluster.kubectl("annotate", scaled, _IN, "--overwrite", annotation)


@contextmanager
def paused(replicas: int | None = None) -> Generator[None]:
    """KEDA leaves the replicas of the worker and the engine alone while the block
    runs: as they are, or at ``replicas``. Resumed after."""
    if replicas is None:
        key, value = "autoscaling.keda.sh/paused", "true"
    else:
        key, value = "autoscaling.keda.sh/paused-replicas", str(replicas)
    try:
        _annotate(f"{key}={value}")
        _wait(*_OBJECTS, "--for=condition=Paused")
        # KEDA says it is paused before it removes its autoscalers, which would
        # go on setting the replicas until then.
        _wait(*_AUTOSCALERS, "--for=delete")
        if replicas is not None:
            deployments = [f"deployment/{name}" for name in SCALED]
            _wait(*deployments, f"--for=jsonpath={{.spec.replicas}}={replicas}")
        yield
    finally:
        _annotate(f"{key}-")
        _wait(*_OBJECTS, "--for=condition=Paused=false")
        # One at a time: a wait for several fails while two are still missing.
        for autoscaler in _AUTOSCALERS:
            _wait(autoscaler, "--for=create")
