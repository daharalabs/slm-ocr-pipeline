"""The project's two images on kind (C93): built as ``just images`` builds them,
loaded into the cluster and named by their tag in the kind overlay, which never
pulls them.

The tag is the commit's, so the overlay cannot hold it: ``write_tag`` writes it
as a Kustomize component in ``overlays/kind/image-tag/``, which git ignores.
"""

import json
import subprocess
import sys
from pathlib import Path

from slm_kube import OVERLAYS, ROOT, manifests

DIRECTORY = OVERLAYS / "kind" / "image-tag"
# scripts/images.py, which names and builds both.
_SCRIPT = ROOT / "scripts" / "images.py"


def write_tag(tag: str, directory: Path = DIRECTORY) -> None:
    """The component that gives the project's images ``tag``."""
    component = {
        "apiVersion": "kustomize.config.k8s.io/v1alpha1",
        "kind": "Component",
        "images": [{"name": name, "newTag": tag} for name in manifests.PROJECT_IMAGES],
    }
    directory.mkdir(parents=True, exist_ok=True)
    # JSON, which is YAML, and keeps a tag of digits a string.
    (directory / "kustomization.yaml").write_text(
        json.dumps(component, indent=2) + "\n", encoding="utf-8", newline="\n"
    )


def _script(command: str, *, capture: bool) -> str:
    ran = subprocess.run(  # noqa: S603 - the repository's script, no shell
        [sys.executable, str(_SCRIPT), command],
        cwd=ROOT,
        capture_output=capture,
        text=True,
        check=True,
    )
    return ran.stdout.strip() if capture else ""


def tag() -> str:
    """The tag ``build`` gives both images for the tree as it is."""
    return _script("tag", capture=True)


def build() -> None:
    """Build both images for this machine, as ``just images`` does."""
    _script("build", capture=False)


def references(tag: str) -> list[str]:
    return [f"{name}:{tag}" for name in manifests.PROJECT_IMAGES]
