"""KEDA's scaling of the worker and the engine, paused for whatever sets their
replicas itself: the measurements and the tests that scale by hand."""

from collections.abc import Generator
from contextlib import contextmanager

from slm_kube import NAMESPACE, SCALED, cluster

_IN = f"--namespace={NAMESPACE}"


def _wait(*arguments: str) -> None:
    cluster.kubectl("wait", *arguments, _IN, "--timeout=120s")


@contextmanager
def paused(
    replicas: int | None = None, names: tuple[str, ...] = SCALED
) -> Generator[None]:
    """KEDA leaves the replicas of ``names``, the worker and the engine unless
    given, alone while the block runs: as they are, or at ``replicas``. Resumed
    after."""
    if replicas is None:
        key, value = "autoscaling.keda.sh/paused", "true"
    else:
        key, value = "autoscaling.keda.sh/paused-replicas", str(replicas)
    objects = [f"scaledobject/{name}" for name in names]
    # The autoscalers KEDA makes for them.
    autoscalers = [f"hpa/keda-hpa-{name}" for name in names]

    def annotate(annotation: str) -> None:
        for scaled in objects:
            cluster.kubectl("annotate", scaled, _IN, "--overwrite", annotation)

    try:
        annotate(f"{key}={value}")
        _wait(*objects, "--for=condition=Paused")
        # KEDA says it is paused before it removes its autoscalers, which would
        # go on setting the replicas until then.
        _wait(*autoscalers, "--for=delete")
        if replicas is not None:
            deployments = [f"deployment/{name}" for name in names]
            _wait(*deployments, f"--for=jsonpath={{.spec.replicas}}={replicas}")
        yield
    finally:
        annotate(f"{key}-")
        # The autoscalers KEDA makes again are what resuming is. Not the Paused
        # condition: KEDA's scale loop patches the conditions from its cached
        # read of the object, so it can write Paused back as true after KEDA has
        # resumed (seen on kind). KEDA reads the annotation, not the condition.
        # One at a time: a wait for several fails while two are still missing.
        for autoscaler in autoscalers:
            _wait(autoscaler, "--for=create")
