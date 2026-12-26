"""The kind cluster of ``deploy/``: the pinned tools, the local registry, the
cluster and its platform, the job store's Secrets and the measurements of it.
``docs/kubernetes.md`` describes them; the recipes of the ``justfile`` run
``python -m slm_kube``."""

from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
ROOT = DEPLOY.parent
OVERLAYS = DEPLOY / "kubernetes" / "overlays"
PLATFORM = DEPLOY / "kubernetes" / "platform" / "kind"
DASHBOARDS = DEPLOY / "dashboards"

CLUSTER = "slm-ocr"
CONTEXT = f"kind-{CLUSTER}"
NAMESPACE = "slm-ocr"
# The Deployments KEDA scales, each with a ScaledObject of its own name.
SCALED = ("worker", "engine")
