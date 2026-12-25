"""Nothing imports ONNX Runtime while its telemetry is on.

Its official builds start sending at import, and keep a device identifier in the
home directory. So one module imports it, ``slm_ocr.pipeline.layout_onnx``,
which turns the telemetry off first, and everything else goes through that one.
"""

import ast
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

from layout_model_support import environment_of_a_user

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = "core/src/slm_ocr/pipeline/layout_onnx.py"
# The tests that hold code importing ONNX Runtime in a string: one runs it, in a
# process where CI is set so that nothing is sent, and the other only reads it.
CODE_IN_STRINGS = {
    "core/tests/test_onnx_runtime_imports.py",
    "core/tests/test_pipeline_layout_onnx.py",
}

_IN_CODE = re.compile(r"(?:^|[;\n])[ \t]*(?:import|from)[ \t]+onnxruntime\b")
_IMPORTS_BY_NAME = {"__import__", "import_module", "importorskip"}


class Import(NamedTuple):
    line: int
    in_string: bool
    """Whether it is code kept in a string, to be run by ``python -c``."""


def imports_of_onnxruntime(source: str) -> list[Import]:
    """Where ``source`` imports ONNX Runtime: by a statement, by its name through
    ``importlib`` or pytest, or in code kept in a string."""
    found: list[Import] = []
    for node in ast.walk(ast.parse(source)):
        match node:
            case ast.Import(names=names):
                modules = [alias.name for alias in names]
            case ast.ImportFrom(module=str(module), level=0):
                modules = [module]
            case ast.Call(
                func=ast.Name(id=function) | ast.Attribute(attr=function),
                args=[ast.Constant(value=str(module)), *_],
            ) if function in _IMPORTS_BY_NAME:
                modules = [module]
            case ast.Constant(value=str(code)) if _IN_CODE.search(code):
                found.append(Import(node.lineno, in_string=True))
                continue
            case _:
                continue
        if any(module.split(".")[0] == "onnxruntime" for module in modules):
            found.append(Import(node.lineno, in_string=False))
    return found


@pytest.mark.parametrize(
    ("source", "in_string"),
    [
        ("import onnxruntime", False),
        ("import os, onnxruntime.capi as capi", False),
        ("from onnxruntime import InferenceSession", False),
        ("from onnxruntime.capi import _pybind_state", False),
        ("def load():\n    import onnxruntime", False),
        ('importlib.import_module("onnxruntime")', False),
        ('__import__("onnxruntime")', False),
        ('pytest.importorskip("onnxruntime")', False),
        ('run("import onnxruntime")', True),
        ('run("import sys; from onnxruntime import get_device")', True),
        ('CODE = """\nimport sys\n    import onnxruntime\n"""', True),
    ],
)
def test_each_way_of_importing_onnx_runtime_is_seen(
    source: str, in_string: bool
) -> None:
    assert [found.in_string for found in imports_of_onnxruntime(source)] == [in_string]


@pytest.mark.parametrize(
    "source",
    [
        'importlib.metadata.version("onnxruntime")',
        'if name == "onnxruntime": pass',
        'module.startswith("onnxruntime")',
        "from . import onnxruntime",
        '"""The model\'s import of onnxruntime is the adapter\'s."""',
        "import onnxruntime_extensions",
    ],
)
def test_naming_onnx_runtime_is_not_importing_it(source: str) -> None:
    assert imports_of_onnxruntime(source) == []


def test_only_the_layout_adapter_imports_onnx_runtime() -> None:
    # Every Python file of the tree that Git does not ignore.
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        cwd=ROOT,
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout.split("\0")
    found = {
        name: imports
        for name in listed
        if name.endswith(".py")
        and (path := ROOT / name).is_file()
        and (imports := imports_of_onnxruntime(path.read_text(encoding="utf-8")))
    }

    # The scan sees the import there is.
    assert any(not each.in_string for each in found.get(ADAPTER, []))
    others = [
        f"{name}:{each.line}"
        for name, imports in found.items()
        for each in imports
        if not (name in CODE_IN_STRINGS if each.in_string else name == ADAPTER)
    ]
    assert not others, (
        "ONNX Runtime is imported outside slm_ocr.pipeline.layout_onnx, which "
        "turns its telemetry off first: import that module, and use its "
        f"onnxruntime. Found at {', '.join(others)}"
    )


def test_the_test_session_runs_with_onnx_runtimes_telemetry_off() -> None:
    # So that no test, and no process a test starts with this environment, can
    # make it keep its identifier in the home directory of whoever runs them.
    assert os.environ.get("ORT_DISABLE_TELEMETRY") == "1"


# Ends the process if ONNX Runtime is looked for while its telemetry is on,
# before any of it is loaded, so that a failure here sends and keeps nothing.
# Then the pipeline is imported, which reaches the adapter.
_IMPORT_THE_PIPELINE = """
import os, sys

class Guard:
    def find_spec(self, name, path, target=None):
        if name == "onnxruntime" and os.environ.get("ORT_DISABLE_TELEMETRY") != "1":
            sys.exit("ONNX Runtime was imported with its telemetry on")

sys.meta_path.insert(0, Guard())
import slm_ocr.pipeline.parsing

assert "onnxruntime" in sys.modules
"""


def test_the_pipeline_imports_onnx_runtime_only_with_its_telemetry_off(
    tmp_path: Path,
) -> None:
    # As a user's process would, with the variable not set: nothing along the
    # pipeline's imports, a dependency included, reaches ONNX Runtime first.
    run = subprocess.run(  # noqa: S603 - this interpreter, on the code above
        [sys.executable, "-c", _IMPORT_THE_PIPELINE],
        env=environment_of_a_user(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )

    assert run.returncode == 0, run.stderr
