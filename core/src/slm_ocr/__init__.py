"""The pipeline: the portable core that turns a document into elements."""

import os
from importlib.metadata import version

__all__ = ["package_version"]

_DISTRIBUTION = "slm-ocr"


def package_version() -> str:
    """Return the installed version of the ``slm-ocr`` distribution."""
    return version(_DISTRIBUTION)
