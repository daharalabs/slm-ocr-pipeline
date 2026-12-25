"""A stand-in for the SDK's commands, at the one place the harness reaches the
SDK: what it runs in the SDK's environment. It answers ``configure`` with a
small configuration shaped as the SDK's, writes for ``glmocr parse`` what the
SDK writes, and logs what the SDK logs; and a dataset of made-up pages for it.

The pages' bytes are their names: no test here decodes an image.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from olmocrbench_support import FIXTURE as OLMOCRBENCH_FIXTURE
from omnidocbench_support import FIXTURE
from slm_ocr_bench.glmocr_sdk import VERSION, Completed

# Shaped as the SDK's configuration, with a key of each kind the harness reads.
SHIPPED: dict[str, Any] = {
    "server": {"host": "sdk.invalid", "port": 5002},
    "logging": {"level": "INFO"},
    "pipeline": {
        "maas": {
            "enabled": True,
            "api_url": "https://vendor.example/api",
            "api_key": None,
        },
        "ocr_api": {
            "api_host": "127.0.0.1",
            "api_port": 8080,
            "api_url": None,
            "headers": {},
            "model": "glm-ocr",
            "verify_ssl": False,
            "connect_timeout": 30,
        },
        "max_workers": 32,
        "page_loader": {"pdf_dpi": 200},
        "result_formatter": {"enable_merge_formula_numbers": True},
        "layout": {
            "device": None,
            "model_dir": "PaddlePaddle/PP-DocLayoutV3_safetensors",
            "label_task_mapping": {"skip": ["chart", "image"], "text": ["text"]},
        },
    },
}

PACKAGES = {"torch": "0.0.0", "transformers": "0.0.0"}


@dataclass
class Page:
    """What the stand-in makes of one page."""

    markdown: str | None = None
    """``None`` for the page's name."""

    failed_requests: int = 0
    failed_layout: bool = False
    loaded: bool = True
    rendered: bool = True
    """Whether the page of a PDF could be rendered. The SDK goes on without one
    that could not, and names it by its file, not its number."""
    saved: bool = True
    unrecognised: bool = False
    """A region without content that no line of the log names."""


@dataclass
class Run:
    """One run of a command."""

    command: list[str]
    environment: dict[str, str]
    directory: Path
    stdin: str | None


@dataclass
class FakeSdk:
    """Runs the commands the harness gives the SDK's environment."""

    pages: Callable[[str, int], Page] = lambda name, attempt: Page()
    """What each page gives, by its name and how often it was parsed."""

    effective: Callable[[dict[str, Any]], dict[str, Any]] = lambda made: made
    """What the SDK makes of the changed configuration."""

    version: str = VERSION
    shipped: dict[str, Any] = field(default_factory=lambda: SHIPPED)
    """The SDK's own configuration."""
    parse_fails: Callable[[int], Completed | None] = lambda number: None
    """For chunk ``number``, from 0, a command that fails in place of parsing."""

    before_parse: Callable[[int], None] = lambda number: None
    stops_at: Callable[[int, str], bool] = lambda index, name: False
    """Whether parsing stops at the page ``name``, at ``index`` of its chunk: as
    when the SDK shuts its pipeline down, or its process dies, it and the pages
    after it are not written and no line of the log blames any."""
    driver_fails: str | None = None
    answered: str | None = None
    """What ``configure`` answers in place of its answer."""

    logs: tuple[str, ...] = ()
    """Lines the SDK logs of a chunk besides those about its pages."""

    reformatted: Callable[[str, dict[str, Any]], str] | None = None
    runs: list[Run] = field(default_factory=list[Run])
    chunks: list[list[str]] = field(default_factory=list[list[str]])
    """The names of the pages each ``parse`` was given."""

    attempts: dict[str, int] = field(default_factory=dict[str, int])

    def __call__(
        self,
        command: Sequence[str],
        environment: Mapping[str, str],
        directory: Path,
        stdin: str | None,
    ) -> Completed:
        self.runs.append(Run(list(command), dict(environment), directory, stdin))
        if "parse" in command:
            return self._parse(command)
        if self.driver_fails is not None:
            return Completed(1, "", f"Traceback ...\n{self.driver_fails}")
        if "configure" in command:
            return self._configure(command, stdin or "")
        return self._reformat(command, stdin or "")

    def _configure(self, command: Sequence[str], stdin: str) -> Completed:
        made = json.loads(json.dumps(self.shipped))
        for dotted, value in json.loads(stdin).items():
            *parents, last = dotted.split(".")
            section = made
            for parent in parents:
                section = section[parent]
            section[last] = value
        output = Path(command[command.index("--output") + 1])
        output.write_text(json.dumps(made))
        if self.answered is not None:
            return Completed(0, self.answered, "")
        answer = {
            "version": self.version,
            "packages": PACKAGES,
            "effective": self.effective(made),
            "shipped": self.shipped,
        }
        return Completed(0, "a library's line\n" + json.dumps(answer) + "\n", "")

    def _parse(self, command: Sequence[str]) -> Completed:
        number = len(self.chunks)
        staging = Path(command[command.index("parse") + 1])
        output = Path(command[command.index("--output") + 1])
        staged = sorted(staging.iterdir())
        names = [path.read_text("utf-8") for path in staged]
        self.chunks.append(names)
        self.before_parse(number)
        if failed := self.parse_fails(number):
            return failed
        said = ["Loading images: staging", f"Found {len(staged)} file(s)"]
        said.append(f"Parsing:   0%|          | 0/{len(staged)} [00:00<?, ?file/s]")
        said += self.logs
        loaded = 0
        for index, (path, name) in enumerate(zip(staged, names, strict=True)):
            if self.stops_at(index, name):
                said.append("Error: HealthWatchdog: the service is no longer available")
                return Completed(1, "", "\r".join(said) + "\n")
            self.attempts[name] = self.attempts.get(name, 0) + 1
            page = self.pages(name, self.attempts[name])
            directory = output / path.stem
            directory.mkdir(parents=True)
            progress = "Parsing:  50%|#####     | 1/2 [00:01<00:01]"
            regions = [{"label": "image", "content": None, "bbox_2d": [0, 0, 1, 1]}]
            loads = page.loaded and page.rendered
            if loads:
                number_loaded, loaded = loaded, loaded + 1
                said += [
                    f"{progress}Recognition failed for page {number_loaded}: HTTP 500"
                ] * page.failed_requests
                if page.failed_layout:
                    said.append(
                        "Layout detection failed for pages "
                        f"[{number_loaded}], skipping batch: no memory"
                    )
            elif not page.loaded:
                said.append(f"{progress}Skipping source (unit {index}): broken")
            else:
                said.append(
                    f"{progress}Skipping page 0 of '{path.resolve()}' "
                    "(render failed): broken"
                )
            markdown = page.markdown if page.markdown is not None else f"{name}\n"
            empty = not loads or page.failed_layout or markdown == ""
            if not empty:
                # A region that was not read is left out of the Markdown, which
                # holds the others.
                if page.failed_requests or page.unrecognised:
                    regions.append({"label": "text", "content": None, "bbox_2d": None})
                regions.append({"label": "text", "content": markdown, "bbox_2d": None})
                (directory / f"{path.stem}.md").write_text(markdown, "utf-8")
            (directory / f"{path.stem}.json").write_text("[]")
            (directory / f"{path.stem}_model.json").write_text(
                json.dumps([[] if empty else regions])
            )
            if not page.saved:
                said.append(f"Failed: {path.name}: disk full")
        return Completed(0, "", "\r".join(said) + "\nAll done!\n")

    def _reformat(self, command: Sequence[str], stdin: str) -> Completed:
        raw = Path(command[command.index("--raw") + 1])
        output = Path(command[command.index("--output") + 1])
        settings = json.loads(stdin)
        for path in sorted(raw.rglob("*.json")):
            pages = json.loads(path.read_text("utf-8"))
            text = "".join(
                region["content"]
                for regions in pages
                for region in regions
                if region["content"]
            )
            if self.reformatted is not None:
                text = self.reformatted(text, settings)
            target = output / path.relative_to(raw).with_suffix(".md")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, "utf-8")
        return Completed(0, "", "")


def dataset_of(directory: Path, names: Sequence[str]) -> Path:
    """A dataset of pages named ``names``, in OmniDocBench's format."""
    images = directory / "images"
    images.mkdir(parents=True)
    for name in names:
        (images / name).write_text(name, "utf-8")
    ground_truth = [{"page_info": {"image_path": name}} for name in names]
    (directory / "OmniDocBench.json").write_text(json.dumps(ground_truth))
    (directory / "dataset.json").write_bytes((FIXTURE / "dataset.json").read_bytes())
    return directory


def named(count: int) -> list[str]:
    return [f"page{number}.png" for number in range(count)]


def pdf_dataset_of(directory: Path, names: Sequence[str]) -> Path:
    """A dataset of PDFs named ``names``, such as ``tables/a.pdf``, in
    olmOCR-bench's format, with one test for each, in a file named after its
    folder. A PDF's bytes are its name: no test here renders one."""
    bench = directory / "bench_data"
    tests: dict[str, list[dict[str, Any]]] = {}
    for name in names:
        path = bench / "pdfs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, "utf-8")
        tests.setdefault(Path(name).parent.as_posix(), []).append(
            {"pdf": name, "page": 1, "id": f"{Path(name).stem}_1", "type": "present"}
        )
    for category, held in tests.items():
        lines = "".join(json.dumps(test) + "\n" for test in held)
        (bench / f"{category}.jsonl").write_text(lines, "utf-8")
    (directory / "dataset.json").write_bytes(
        (OLMOCRBENCH_FIXTURE / "dataset.json").read_bytes()
    )
    return directory
