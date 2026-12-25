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
import textwrap
import warnings
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import pytest

from layout_model_support import environment_of_a_user

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = "core/src/slm_ocr/pipeline/layout_onnx.py"

# What a statement in a string looks like, for a string that does not parse.
_IN_CODE = re.compile(
    r"(?:^|[;\n])[ \t]*(?:from[ \t]+onnxruntime\b"
    r"|import[ \t]+(?:[\w.]+(?:[ \t]+as[ \t]+\w+)?[ \t]*,[ \t]*)*onnxruntime\b)"
)
# The functions that import what they are given by name, and the keyword that
# gives it: Python's, importlib's, pytest's and runpy's.
_BY_NAME = {
    "__import__": "name",
    "import_module": "name",
    "importorskip": "modname",
    "run_module": "mod_name",
    "run_path": "path_name",
}


class Import(NamedTuple):
    line: int
    code: str | None
    """The string that holds it, when it is code kept in one, to be run by
    ``python -c``."""


def _named_by(call: ast.Call) -> list[str]:
    """The module that ``call`` imports by name, if it is a call that does."""
    match call.func:
        case ast.Name(id=function) | ast.Attribute(attr=function) if (
            function in _BY_NAME
        ):
            keyword = _BY_NAME[function]
        case _:
            return []
    given = [*call.args[:1], *(k.value for k in call.keywords if k.arg == keyword)]
    names = [
        each.value
        for each in given
        if isinstance(each, ast.Constant) and isinstance(each.value, str)
    ]
    if function == "run_path":
        # A file of the package, wherever it is installed.
        return ["onnxruntime" for n in names if "onnxruntime" in re.split(r"[\\/]", n)]
    return names


def _imports_when_run(code: str) -> bool:
    """Whether ``code``, the value of a string, imports ONNX Runtime if it is run."""
    if "onnxruntime" not in code:
        return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # Such as an odd escape in prose.
            return bool(imports_of_onnxruntime(textwrap.dedent(code)))
    except (SyntaxError, ValueError):  # Prose, or a fragment of some code.
        return _IN_CODE.search(code) is not None


def imports_of_onnxruntime(source: str) -> list[Import]:
    """Where ``source`` imports ONNX Runtime: by a statement, by its name through
    ``importlib``, pytest or ``runpy``, or in code kept in a string."""
    found: list[Import] = []
    for node in ast.walk(ast.parse(source)):
        match node:
            case ast.Import(names=names):
                modules = [alias.name for alias in names]
            case ast.ImportFrom(module=str(module), level=0):
                modules = [module]
            case ast.Call():
                modules = _named_by(node)
            case ast.Constant(value=str(code)) if _imports_when_run(code):
                found.append(Import(node.lineno, code))
                continue
            case _:
                continue
        if any(module.split(".")[0] == "onnxruntime" for module in modules):
            found.append(Import(node.lineno, code=None))
    return found


# Each way of importing it, and whether it is code in a string.
_WAYS = [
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
    ('run([python, "-c", "import os, onnxruntime"])', True),
    ('run([python, "-c", "import numpy as np, onnxruntime as ort"])', True),
    ('run([python, "-c", "if True: import onnxruntime"])', True),
    ('run("import os, onnxruntime\\nprint(")', True),
    ('importlib.import_module(name="onnxruntime")', False),
    ('pytest.importorskip(modname="onnxruntime")', False),
    ('runpy.run_module("onnxruntime.tools.symbolic_shape_infer")', False),
    ('runpy.run_module(mod_name="onnxruntime")', False),
    ('runpy.run_path("site-packages/onnxruntime/tools/make_dynamic.py")', False),
]
# Code that a test runs, in a process where CI is set so that nothing is sent.
_RUN_BY_A_TEST = "import onnxruntime; import slm_ocr.pipeline.layout_onnx"
# The strings of the tests that hold code importing ONNX Runtime. Each may stand
# once in its file: any other string that imports it fails the scan.
KNOWN_STRINGS = {
    "core/tests/test_pipeline_layout_onnx.py": [_RUN_BY_A_TEST],
    "core/tests/test_onnx_runtime_imports.py": [
        _RUN_BY_A_TEST,
        *(source for source, _ in _WAYS),
    ],
}


@pytest.mark.parametrize(("source", "in_string"), _WAYS)
def test_each_way_of_importing_onnx_runtime_is_seen(
    source: str, in_string: bool
) -> None:
    found = imports_of_onnxruntime(source)

    assert [each.code is not None for each in found] == [in_string]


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


@pytest.mark.parametrize(
    "source",
    [
        'run([python, "-m", "onnxruntime.tools.convert_onnx_models_to_ort"])',
        """run("python -c 'import onnxruntime'")""",
    ],
)
def test_a_module_run_with_m_or_through_a_shell_is_out_of_reach(source: str) -> None:
    # What docs/pipeline.md says the scan cannot see.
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
    assert any(each.code is None for each in found.get(ADAPTER, []))
    others: list[str] = []
    for name, imports in found.items():
        known = Counter(KNOWN_STRINGS.get(name, []))
        for each in imports:
            if each.code is None:
                if name != ADAPTER:
                    others.append(f"{name}:{each.line}")
            elif known[each.code]:
                known[each.code] -= 1
            else:
                others.append(f"{name}:{each.line}")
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
_GUARD = """
import os, sys

class Guard:
    def find_spec(self, name, path, target=None):
        if name == "onnxruntime" and os.environ.get("ORT_DISABLE_TELEMETRY") != "1":
            sys.exit("ONNX Runtime was imported with its telemetry on")

sys.meta_path.insert(0, Guard())
"""

# What each process that runs the pipeline imports, its own module first. Each
# reaches the adapter.
_ENTRY_POINTS = {
    "slm-ocr": """
import slm_ocr.pipeline.cli
import slm_ocr.pipeline.parsing
""",
    # It imports the pipeline where it uses it: these are what it imports there.
    "slm-ocr-parse-job": """
import slm_ocr_worker.parse_job
import slm_ocr.pipeline.settings
import slm_ocr_worker.config
import PIL.Image
import slm_ocr.pipeline.layout_onnx
import slm_ocr.pipeline.parsing
""",
    "slm-ocr-bench": """
import slm_ocr_bench.cli
""",
}


@pytest.mark.parametrize("command", _ENTRY_POINTS)
def test_each_command_imports_onnx_runtime_only_with_its_telemetry_off(
    command: str, tmp_path: Path
) -> None:
    # As a user's process would, with the variable not set: nothing along the
    # command's imports, a dependency included, reaches ONNX Runtime first.
    code = _GUARD + _ENTRY_POINTS[command] + 'assert "onnxruntime" in sys.modules\n'
    run = subprocess.run(  # noqa: S603 - this interpreter, on the code above
        [sys.executable, "-c", code],
        env=environment_of_a_user(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )

    assert run.returncode == 0, run.stderr
