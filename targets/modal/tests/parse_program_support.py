"""A stand-in for the installed parse program, ``slm-ocr-parse-job``, which a test
puts first on ``PATH``: no weights are needed."""

import sys
from pathlib import Path

EXAMPLE = Path(__file__).parents[3] / "contracts/examples/valid/two-stage-pdf.json"


def program(directory: Path, body: str) -> None:
    """A parse program in ``directory``, which stands in for the installed one."""
    path = directory / "slm-ocr-parse-job"
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(0o755)


def answers_with_the_example(directory: Path) -> Path:
    """A parse program that answers every job ``succeeded``, and writes the
    environment it was given to the file whose path is returned."""
    seen = directory / "environment.json"
    program(
        directory,
        "import json, os, sys\n"
        "sys.stdin.buffer.read()\n"
        f"with open({str(seen)!r}, 'w') as file:\n"
        "    json.dump(dict(os.environ), file)\n"
        f"with open({str(EXAMPLE)!r}) as file:\n"
        "    result = json.load(file)\n"
        'json.dump({"outcome": "succeeded", "result": result}, sys.stdout)\n',
    )
    return seen
