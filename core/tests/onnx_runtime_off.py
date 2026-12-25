"""A pytest plugin that every run loads (``addopts`` in ``pyproject.toml``).

ONNX Runtime's official builds send telemetry, and keep a device identifier in
the home directory, unless this is set before it starts. It is set for the whole
session, before any test module is imported, and the processes that tests start
inherit it. The tests of what the code does about it take it away again.
"""

import os

os.environ["ORT_DISABLE_TELEMETRY"] = "1"
