"""Pausing and resuming KEDA's scaling, against a ``kubectl`` that records what it
is asked. No cluster: CI's Python job runs these."""

import subprocess

import pytest

from slm_kube import cluster, scaling


def test_resuming_waits_for_the_autoscalers_and_not_for_the_paused_condition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def kubectl(*arguments: str) -> subprocess.CompletedProcess[str]:
        command = " ".join(arguments)
        asked.append(command)
        # KEDA's scale loop can write the conditions back as it read them, so
        # that a resumed object goes on saying it is paused (seen on kind).
        assert "Paused=false" not in command, "the condition may never say so"
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(cluster, "kubectl", kubectl)
    with scaling.paused():
        asked.clear()

    resumed = [c for c in asked if "autoscaling.keda.sh/paused-" in c]
    assert len(resumed) == len(("worker", "engine"))
    for name in ("worker", "engine"):
        [waited] = [c for c in asked if f"hpa/keda-hpa-{name}" in c]
        assert "--for=create" in waited
