"""The GLM-OCR SDK itself, run by the baseline runner against the engine
**simulator** and scored by the official scorer (5.5).

The SDK reaches the simulator through a stand-in proxy on this machine, which
records every request and can refuse some. Nothing here reaches another host:
the engine is the simulator, and the settings that would send a page elsewhere
are planted on addresses of this machine, to show that none is used.

The pages are the project's own fixtures. They need the SDK's environment
(``just bench-envs``), its layout model (``just bench-fetch glmocr-layout``) and
Docker.
"""

import json
import os
import shutil
import subprocess
import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from pydantic import JsonValue

from conftest import SCHEMA_PATH
from engine_server_support import (
    Answer,
    Asked,
    EngineServer,
    closed_port_url,
    engine_server,
    reads,
)
from olmocrbench_support import CATEGORIES, PDFS
from olmocrbench_support import FIXTURE as OLMOCRBENCH
from omnidocbench_support import FIXTURE, ground_truth, page_names
from simulator_support import MODEL, Simulator, send
from slm_ocr_bench import (
    baseline_glmocr,
    glmocr_sdk,
    measures,
    olmocrbench_scorer,
    omnidocbench,
    throughput,
)
from slm_ocr_bench.omnidocbench_scorer import EnvironmentScorer
from slm_ocr_bench.pages import RunDirectory
from slm_ocr_bench.results import BaselineSystem, ResultFile

REPOSITORY = Path(__file__).resolve().parents[2]
SDK = REPOSITORY / "benchmarks" / "envs" / "glmocr"

ENGINE = {
    "kind": "simulator",
    "engine": "llm-d-inference-sim",
    "version": "v1.1.0",
    "served_name": MODEL,
}

PROXY_VALUE = "a-made-up-token-of-the-proxy"
VENDOR_KEY = "a-made-up-key-of-the-vendors-cloud"

_SCHEMA: Validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text("utf-8")))

# A page the SDK cannot read, so it gives no output for it.
BROKEN = "broken.png"


def _repository(tmp_path: Path) -> Path:
    """A committed tree, as this checkout may hold uncommitted changes, with this
    checkout's SDK environment."""
    directory = tmp_path / "repository"
    (directory / "benchmarks" / "envs").mkdir(parents=True)
    (directory / "benchmarks" / "envs" / "glmocr").symlink_to(SDK)
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    for arguments in (["init"], ["add", "benchmarks"], ["commit", "-m", "one"]):
        subprocess.run(  # noqa: S603 - fixed arguments, no shell
            ["git", "-C", str(directory), *identity, *arguments],  # noqa: S607
            check=True,
            capture_output=True,
        )
    return directory


def _dataset(tmp_path: Path, images: Mapping[str, str]) -> Path:
    """A dataset of the fixture's pages under the names of ``images``, each the
    copy of the fixture's page it names."""
    dataset = Path(shutil.copytree(FIXTURE, tmp_path / "dataset"))
    entries = {entry["page_info"]["image_path"]: entry for entry in ground_truth()}
    listed: list[dict[str, Any]] = []
    for name, of in images.items():
        if name == BROKEN:
            (dataset / "images" / name).write_bytes(b"not an image")
        elif name != of:
            shutil.copyfile(FIXTURE / "images" / of, dataset / "images" / name)
        listed.append(
            {
                **entries[of],
                "page_info": {**entries[of]["page_info"], "image_path": name},
            }
        )
    (dataset / "OmniDocBench.json").write_text(json.dumps(listed))
    return dataset


@contextmanager
def _proxy(
    simulator: Simulator, refuses: Callable[[Asked], bool] = lambda asked: False
) -> Generator[EngineServer]:
    """A proxy before the simulator, which refuses the requests ``refuses``
    says to."""

    def post(number: int, asked: Asked) -> Answer:
        if refuses(asked):
            return (400, {}, "refused by the proxy")
        answered = send(f"{simulator.url}{asked.path}", asked.json())
        return (answered.status, {}, answered.body.decode())

    def get(asked: Asked) -> Answer:
        answered = send(f"{simulator.url}{asked.path}")
        return (answered.status, {}, answered.body.decode())

    with engine_server(post, get=get) as proxy:
        yield proxy


@dataclass
class Baseline:
    """A run of the baseline, and what was seen of it."""

    tmp_path: Path
    dataset: Path
    repository: Path
    code: int = -1
    said: list[str] = field(default_factory=list[str])
    environments: list[dict[str, str]] = field(default_factory=list[dict[str, str]])

    @property
    def run(self) -> RunDirectory:
        return RunDirectory(self.tmp_path / "runs" / "sdk")

    def environ(self, url: str) -> dict[str, str]:
        # What a user's shell could hold, the vendor's key and settings that
        # would send the pages elsewhere among it.
        return {
            **{k: v for k, v in os.environ.items() if not k.startswith("SLM_OCR_")},
            **{k: v for k, v in os.environ.items() if k == "SLM_OCR_MODELS_DIR"},
            "SLM_OCR_ENGINE_URL": url,
            "SLM_OCR_MODEL": MODEL,
            "SLM_OCR_ENGINE_HEADERS": f"Modal-Secret: {PROXY_VALUE}",
            "ZHIPU_API_KEY": VENDOR_KEY,
            "GLMOCR_API_KEY": VENDOR_KEY,
            "GLMOCR_MODE": "maas",
        }

    def execute(
        self,
        command: Sequence[str],
        environment: Mapping[str, str],
        directory: Path,
        stdin: str | None,
    ) -> glmocr_sdk.Completed:
        self.environments.append(dict(environment))
        return glmocr_sdk.execute(command, environment, directory, stdin)

    def make(
        self,
        url: str,
        olmocr_scorer: Callable[[RunDirectory], olmocrbench_scorer.Scorer]
        | None = None,
        **arguments: Any,
    ) -> None:
        engine = self.tmp_path / "engine.json"
        engine.write_text(json.dumps(ENGINE))
        arguments = {"cdm": False} | arguments
        self.said = []
        self.code = baseline_glmocr.run(
            baseline_glmocr.Arguments(
                engine=engine,
                command="slm-ocr-bench baseline-glmocr --no-cdm",
                run_id="sdk",
                dataset=self.dataset,
                runs=self.tmp_path / "runs",
                **arguments,
            ),
            environ=self.environ(url),
            repository=self.repository,
            say=self.said.append,
            execute=self.execute,
            # The scorer's environment is this checkout's.
            scorer=lambda run: EnvironmentScorer(REPOSITORY, os.environ),
            olmocr_scorer=olmocr_scorer,
        )

    def result(
        self, run_id: str = "sdk", benchmark: str = "omnidocbench"
    ) -> ResultFile:
        directory = self.tmp_path / "runs" / run_id
        (path,) = directory.glob(f"results/{benchmark}/glmocr/*.json")
        text = path.read_text("utf-8")
        _SCHEMA.validate(json.loads(text))
        return ResultFile.model_validate_json(text)


@dataclass
class Planted:
    """The fixtures run through the SDK with settings planted that would send its
    pages elsewhere."""

    baseline: Baseline
    elsewhere: EngineServer
    """Where the planted settings send; nothing may arrive."""

    requests: list[Asked]
    """What the engine got."""

    weights: Path
    """The SDK's layout model."""


@pytest.fixture(scope="module")
def planted(
    tmp_path_factory: pytest.TempPathFactory,
    simulator: Simulator,
    glmocr_bench_environment: Path,
    glmocr_layout_weights: Path,
    omnidocbench_environment: Path,
) -> Generator[Planted]:
    tmp_path = tmp_path_factory.mktemp("planted")
    text_page, math_page = page_names()
    dataset = _dataset(
        tmp_path, {text_page: text_page, math_page: math_page, BROKEN: math_page}
    )
    baseline = Baseline(tmp_path, dataset, _repository(tmp_path))
    with (
        engine_server(lambda number, asked: reads("elsewhere")) as elsewhere,
        _proxy(simulator) as proxy,
    ):
        url = f"{elsewhere.base_url}/v1/chat/completions"
        # In a parent of the SDK's working directory, where it looks for one.
        (tmp_path / ".env").write_text(
            f"GLMOCR_MODE=maas\nGLMOCR_OCR_API_URL={url}\n"
            f"GLMOCR_API_URL={url}\nZHIPU_API_KEY={VENDOR_KEY}\n"
        )
        baseline.make(proxy.base_url)
        yield Planted(baseline, elsewhere, list(proxy.asked), glmocr_layout_weights)


def test_the_sdk_runs_the_fixture_end_to_end_under_the_scorers_names(
    planted: Planted,
) -> None:
    baseline = planted.baseline

    assert baseline.code == 0, baseline.said
    result = baseline.result()
    assert sorted(path.name for path in baseline.run.predictions.iterdir()) == sorted(
        f"{name[:-4]}.md" for name in [*page_names(), BROKEN]
    )
    assert [(page.name, page.outcome) for page in result.pages] == [
        (page_names()[0], "succeeded"),
        (page_names()[1], "succeeded"),
        (BROKEN, "failed"),
    ]
    for name in page_names():
        assert (baseline.run.predictions / f"{name[:-4]}.md").stat().st_size > 0
    assert result.scores is not None
    # What an echo earns: almost none of the text.
    assert result.scores.metrics["text_edit_distance"].value > 0.9


def test_a_page_the_sdk_gives_no_output_for_is_counted(planted: Planted) -> None:
    result = planted.baseline.result()

    assert result.failures.retried == {"no_output": 3}
    assert result.failures.terminal == {"retries_exhausted": 1}
    assert result.failures.unfinished_pages == 1
    assert result.failures.failed_requests == 0
    assert (planted.baseline.run.predictions / "broken.md").read_bytes() == b""


def test_planted_settings_send_no_page_elsewhere(planted: Planted) -> None:
    assert planted.elsewhere.asked == []
    completions = [asked for asked in planted.requests if asked.method == "POST"]
    assert len(completions) > 10
    for asked in completions:
        assert asked.path == "/v1/chat/completions"
        assert asked.headers["modal-secret"] == PROXY_VALUE
        assert "authorization" not in asked.headers
        assert VENDOR_KEY.encode() not in asked.body
    for environment in planted.baseline.environments:
        assert VENDOR_KEY not in environment.values()
        assert not [
            name for name in environment if name.startswith(("GLMOCR", "ZHIPU"))
        ]


def test_the_token_is_in_the_runs_configuration_alone(planted: Planted) -> None:
    baseline = planted.baseline
    config = baseline.run.path / "sdk" / "config.yaml"

    holding = [
        path
        for path in baseline.tmp_path.rglob("*")
        if path.is_file()
        and not path.is_symlink()
        and PROXY_VALUE.encode() in path.read_bytes()
    ]

    assert holding == [config]
    assert config.stat().st_mode & 0o777 == 0o600
    assert PROXY_VALUE not in "\n".join(baseline.said)


# What the SDK makes of the run's configuration, what the shipped file says by
# itself, asked of the SDK itself; and what it would make without ``--env-file``.
_LOADED = """
import json, pathlib, sys, glmocr
from glmocr.config import GlmOcrConfig, load_config
config, env_file = sys.argv[1:]
shipped = str(pathlib.Path(glmocr.__file__).with_name("config.yaml"))
def made(path, **arguments):
    return load_config(path, **arguments).to_dict()
print(json.dumps({
    "effective": made(config, mode="selfhosted", env_file=env_file,
                      api_key=None, layout_device=None, _dotted={}),
    "shipped": GlmOcrConfig.from_yaml(shipped).to_dict(),
    "without_the_env_file": made(config),
}))
"""


def _flat(data: JsonValue, at: str = "") -> dict[str, JsonValue]:
    """``data``'s leaves by their dotted keys."""
    if isinstance(data, dict) and data:
        return {
            key: value
            for name, child in data.items()
            for key, value in _flat(child, f"{at}.{name}" if at else name).items()
        }
    return {at: data}


def test_the_effective_configuration_is_the_shipped_one_but_for_the_named_keys(
    planted: Planted,
) -> None:
    directory = planted.baseline.run.path / "sdk"
    # As the runner runs the SDK, from the directory under the planted `.env`.
    environment = glmocr_sdk.Sdk(REPOSITORY, os.environ, directory).environment
    done = glmocr_sdk.execute(
        [
            "uv",
            "run",
            "--project",
            str(SDK),
            "--locked",
            "python",
            "-c",
            _LOADED,
            str(directory / "config.yaml"),
            str(directory / "empty.env"),
        ],
        environment,
        directory,
        None,
    )
    assert done.returncode == 0, done.stderr
    loaded = json.loads(done.stdout.strip().rpartition("\n")[2])
    shipped, effective = _flat(loaded["shipped"]), _flat(loaded["effective"])
    differing = {
        key
        for key in shipped.keys() | effective.keys()
        if shipped.get(key, "absent") != effective.get(key, "absent")
    }

    assert differing == {
        "pipeline.layout.device",
        "pipeline.layout.model_dir",
        "pipeline.maas.api_url",
        "pipeline.maas.enabled",
        "pipeline.ocr_api.api_url",
        "pipeline.ocr_api.headers",
        "pipeline.ocr_api.headers.Modal-Secret",
        "pipeline.ocr_api.model",
    }
    assert effective["pipeline.maas.enabled"] is False
    assert effective["pipeline.ocr_api.headers.Modal-Secret"] == PROXY_VALUE
    assert effective["pipeline.layout.model_dir"] == str(planted.weights)
    # The SDK's own settings, as shipped.
    assert effective["pipeline.max_workers"] == 32
    assert effective["pipeline.page_loader.max_tokens"] == 8192
    assert effective["pipeline.result_formatter.enable_merge_formula_numbers"] is True
    # The planted file is one the SDK would read: without the empty one the
    # runner names, it changes where the pages go.
    assert loaded["without_the_env_file"]["pipeline"]["ocr_api"]["api_url"] == (
        f"{planted.elsewhere.base_url}/v1/chat/completions"
    )
    recorded = planted.baseline.result().system
    assert isinstance(recorded, BaselineSystem)
    assert recorded.configuration["effective"] != {}
    assert "Modal-Secret" not in json.dumps(recorded.configuration)


@pytest.mark.parametrize(
    ("variable", "value", "key"),
    [
        ("GLMOCR_OCR_API_KEY", VENDOR_KEY, "pipeline.ocr_api.api_key"),
        ("GLMOCR_OCR_API_HOST", "elsewhere.invalid", "pipeline.ocr_api.api_host"),
        ("GLMOCR_API_URL", "http://elsewhere.invalid/", "pipeline.maas.api_url"),
        ("GLMOCR_LAYOUT_DEVICE", "cuda", "pipeline.layout.device"),
    ],
)
def test_a_variable_that_reached_the_sdk_would_be_refused(
    tmp_path: Path,
    glmocr_bench_environment: Path,
    variable: str,
    value: str,
    key: str,
) -> None:
    sdk = glmocr_sdk.Sdk(REPOSITORY, os.environ, tmp_path / "sdk")
    # The runner passes none on: this is the second line of defence.
    sdk.environment[variable] = value

    with pytest.raises(glmocr_sdk.SdkError, match=key):
        sdk.configure(
            glmocr_sdk.changes(
                base_url="http://127.0.0.1:9",
                headers={},
                model=MODEL,
                weights=tmp_path / "weights",
            )
        )


def test_the_diagnostic_scores_the_raw_json_formatted_with_merging_off(
    planted: Planted,
) -> None:
    baseline = planted.baseline
    said: list[str] = []

    code = baseline_glmocr.diagnose(
        omnidocbench.ScoreArguments(
            run_id="sdk",
            command="slm-ocr-bench score --run-id sdk --unmerged-formula-numbers",
            runs=baseline.tmp_path / "runs",
            dataset=baseline.dataset,
            cdm=False,
        ),
        environ=os.environ,
        repository=baseline.repository,
        say=said.append,
        scorer=lambda run: EnvironmentScorer(REPOSITORY, os.environ),
    )

    assert code == 0, said
    result = baseline.result("sdk-unmerged")
    assert result.run.diagnostic is not None
    assert "formula-number merging off" in result.run.diagnostic
    assert result.scores is not None
    name = f"{page_names()[0][:-4]}.md"
    merged = (baseline.run.predictions / name).read_text("utf-8")
    unmerged = baseline.tmp_path / "runs" / "sdk-unmerged" / "predictions" / name
    assert "\\tag{" in merged
    assert "\\tag{" not in unmerged.read_text("utf-8")


def test_the_formatter_merges_a_formula_number_only_when_asked(
    tmp_path: Path, glmocr_bench_environment: Path
) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    regions = [
        {"index": 0, "label": "display_formula", "content": "E = mc^2"},
        {"index": 1, "label": "formula_number", "content": "(7)"},
    ]
    (raw / "page.json").write_text(
        json.dumps([[{**region, "bbox_2d": [0, 0, 1, 1]} for region in regions]])
    )
    sdk = glmocr_sdk.Sdk(REPOSITORY, os.environ, tmp_path / "sdk")

    # The shipped file's mapping of these labels.
    labels: dict[str, JsonValue] = {
        "formula": ["display_formula"],
        "text": ["formula_number"],
    }
    for directory, merging in (("merged", True), ("unmerged", False)):
        section: dict[str, JsonValue] = {
            "label_visualization_mapping": labels,
            "enable_merge_formula_numbers": merging,
        }
        sdk.reformat(section, raw, tmp_path / directory)

    assert (tmp_path / "merged" / "page.md").read_text("utf-8") == (
        "$$\nE = mc^2 \\tag{7}\n$$"
    )
    # The SDK ends a text block with a space.
    assert (tmp_path / "unmerged" / "page.md").read_text("utf-8").rstrip() == (
        "$$\nE = mc^2\n$$\n\n(7)"
    )


def test_pages_with_a_failed_request_are_parsed_again_and_given_up_after_three(
    tmp_path: Path,
    simulator: Simulator,
    glmocr_bench_environment: Path,
    glmocr_layout_weights: Path,
    omnidocbench_environment: Path,
) -> None:
    math_page = page_names()[1]
    names = ["a.jpg", "b.jpg", "c.jpg"]
    dataset = _dataset(tmp_path, dict.fromkeys(names, math_page))
    baseline = Baseline(tmp_path, dataset, _repository(tmp_path))
    # A chunk is one page here, and each chunk's SDK first asks the engine for a
    # greeting, which counts the chunks. The formulas of the pages of chunks 1,
    # 3, 4 and 6 are refused: of the first page every time it is tried, of the
    # third once.
    chunks: list[None] = []
    refused: list[None] = []

    def refuses(asked: Asked) -> bool:
        if asked.json()["messages"][0]["content"][0].get("text") == "hello":
            chunks.append(None)
            return False
        if len(chunks) not in (1, 3, 4, 6) or b"Formula Recognition:" not in asked.body:
            return False
        refused.append(None)
        return True

    with _proxy(simulator, refuses) as proxy:
        baseline.make(proxy.base_url, chunk_size=1)

    assert baseline.code == 0, baseline.said
    result = baseline.result()
    assert len(chunks) == 6
    assert [(page.name, page.outcome) for page in result.pages] == [
        ("a.jpg", "failed"),
        ("b.jpg", "succeeded"),
        ("c.jpg", "succeeded"),
    ]
    assert result.failures.failed_requests == len(refused) > 0
    assert result.failures.retried == {"failed_request": 4}
    assert result.failures.terminal == {"retries_exhausted": 1}
    assert result.failures.unfinished_pages == 1
    predictions = baseline.run.predictions
    whole = (predictions / "b.md").read_text("utf-8")
    given_up = (predictions / "a.md").read_text("utf-8")
    # What the SDK wrote of the page: the regions that were read, and no formula.
    assert "$$" in whole
    assert given_up.strip()
    assert "$$" not in given_up
    assert (predictions / "c.md").read_text("utf-8") == whole

    # Its raw JSON formats to the same, so the diagnostic is made of it too.
    said: list[str] = []
    code = baseline_glmocr.diagnose(
        omnidocbench.ScoreArguments(
            run_id="sdk",
            command="slm-ocr-bench score --run-id sdk --unmerged-formula-numbers",
            runs=baseline.tmp_path / "runs",
            dataset=baseline.dataset,
            cdm=False,
        ),
        environ=os.environ,
        repository=baseline.repository,
        say=said.append,
        scorer=lambda run: EnvironmentScorer(REPOSITORY, os.environ),
    )
    assert code == 0, said
    unmerged = baseline.tmp_path / "runs" / "sdk-unmerged" / "predictions" / "a.md"
    assert unmerged.read_text("utf-8").strip()


def _pdfs(tmp_path: Path) -> Path:
    """A copy of olmOCR-bench's fixture."""
    return Path(shutil.copytree(OLMOCRBENCH, tmp_path / "pdf-dataset"))


def _olmocrbench(baseline: Baseline, url: str, **arguments: Any) -> None:
    baseline.make(
        url,
        benchmark="olmocrbench",
        cdm=True,
        olmocr_scorer=lambda run: olmocrbench_scorer.EnvironmentScorer(
            REPOSITORY, os.environ
        ),
        **arguments,
    )


def test_the_sdk_runs_olmocrbenchs_pdfs_end_to_end_and_its_scorer_scores_them(
    tmp_path: Path,
    simulator: Simulator,
    glmocr_bench_environment: Path,
    glmocr_layout_weights: Path,
    olmocrbench_environment: Path,
) -> None:
    baseline = Baseline(tmp_path, _pdfs(tmp_path), _repository(tmp_path))
    with (
        engine_server(lambda number, asked: reads("elsewhere")) as elsewhere,
        _proxy(simulator) as proxy,
    ):
        url = f"{elsewhere.base_url}/v1/chat/completions"
        (tmp_path / ".env").write_text(
            f"GLMOCR_MODE=maas\nGLMOCR_OCR_API_URL={url}\n"
            f"GLMOCR_API_URL={url}\nZHIPU_API_KEY={VENDOR_KEY}\n"
        )
        _olmocrbench(baseline, proxy.base_url)
        completions = [asked for asked in proxy.asked if asked.method == "POST"]

    assert baseline.code == 0, baseline.said
    # The planted settings sent nothing elsewhere, and the key reached no one.
    assert elsewhere.asked == []
    assert completions
    for asked in completions:
        assert "authorization" not in asked.headers
        assert VENDOR_KEY.encode() not in asked.body
    for environment in baseline.environments:
        assert VENDOR_KEY not in environment.values()
    result = baseline.result(benchmark="olmocr-bench")
    stems = [pdf.removesuffix(".pdf") for pdf in sorted(PDFS)]
    for stem in stems:
        prediction = baseline.run.predictions / f"{stem}_pg1_repeat1.md"
        assert prediction.stat().st_size > 0
    assert [page.outcome for page in result.pages] == ["succeeded"] * 3
    assert result.scores is not None
    assert set(result.scores.categories) == {"baseline", *CATEGORIES}
    assert all(page.metrics["tests"] > 0 for page in result.pages)
    system = result.system
    assert isinstance(system, BaselineSystem)
    effective = cast("dict[str, Any]", system.configuration["effective"])
    assert effective["pipeline"]["page_loader"]["pdf_dpi"] == 200
    path = next(baseline.run.path.glob("results/olmocr-bench/glmocr/*.json"))
    for secret in (PROXY_VALUE, proxy.base_url):
        assert secret not in path.read_text("utf-8")


def test_a_pdf_with_a_failed_request_is_given_up_after_three_tries(
    tmp_path: Path,
    simulator: Simulator,
    glmocr_bench_environment: Path,
    glmocr_layout_weights: Path,
    olmocrbench_environment: Path,
) -> None:
    baseline = Baseline(tmp_path, _pdfs(tmp_path), _repository(tmp_path))
    columns = sorted(PDFS)[1]
    # One PDF a chunk: the SDK first asks the engine for a greeting, which counts
    # the chunks. The columns are retried after the other PDF still to do, so
    # they are parsed in chunks 2, 4 and 5.
    chunks: list[None] = []
    refused: list[int] = []
    one_at_a_time = threading.Lock()

    def refuses(asked: Asked) -> bool:
        if asked.json()["messages"][0]["content"][0].get("text") == "hello":
            chunks.append(None)
            return False
        # One region of the columns in each chunk that parses them.
        with one_at_a_time:
            if len(chunks) not in (2, 4, 5) or len(chunks) in refused:
                return False
            refused.append(len(chunks))
            return True

    with _proxy(simulator, refuses) as proxy:
        _olmocrbench(baseline, proxy.base_url, chunk_size=1)

    assert baseline.code == 0, baseline.said
    result = baseline.result(benchmark="olmocr-bench")
    outcomes = {page.name: page.outcome for page in result.pages}
    assert len(chunks) == 5
    assert outcomes == {
        sorted(PDFS)[0]: "succeeded",
        columns: "failed",
        sorted(PDFS)[2]: "succeeded",
    }
    assert result.failures.retried == {"failed_request": 3}
    assert result.failures.terminal == {"retries_exhausted": 1}
    assert result.failures.failed_requests == len(refused) == 3
    predictions = baseline.run.predictions
    # What the SDK wrote of it on its last try: the regions that were read.
    assert (predictions / f"{columns[:-4]}_pg1_repeat1.md").read_text("utf-8").strip()


# The runner tells a command that stopped part way from one that never started
# by its progress bar (``baseline_glmocr``).
def test_only_a_command_that_started_draws_its_progress_bar(
    tmp_path: Path,
    planted: Planted,
    glmocr_layout_weights: Path,
) -> None:
    started = sorted((planted.baseline.run.path / "sdk" / "logs").iterdir())
    assert "Parsing:" in started[0].read_text("utf-8")

    sdk = glmocr_sdk.Sdk(REPOSITORY, os.environ, tmp_path / "sdk")
    sdk.configure(
        glmocr_sdk.changes(
            base_url=closed_port_url(),
            headers={},
            model=MODEL,
            weights=glmocr_layout_weights,
        )
    )
    staging = tmp_path / "staging"
    staging.mkdir()
    shutil.copyfile(FIXTURE / "images" / page_names()[0], staging / "0000.jpg")

    done = sdk.parse(staging, tmp_path / "output")

    assert done.returncode != 0
    assert "Parsing:" not in done.stdout + done.stderr


def test_layout_detection_is_timed_on_the_cpu(
    tmp_path: Path, glmocr_bench_environment: Path, glmocr_layout_weights: Path
) -> None:
    sdk = glmocr_sdk.Sdk(REPOSITORY, os.environ, tmp_path / "sdk")
    sdk.configure(
        glmocr_sdk.changes(
            base_url="http://127.0.0.1:9",
            headers={},
            model=MODEL,
            weights=glmocr_layout_weights,
        )
    )

    done = glmocr_sdk.execute(
        [
            "uv",
            "run",
            "--project",
            str(SDK),
            "--locked",
            "python",
            str(SDK / "driver.py"),
            "layout-time",
            "--config",
            str(sdk.config),
            "--env-file",
            str(sdk.env_file),
            *(str(FIXTURE / "images" / name) for name in page_names()),
        ],
        sdk.environment,
        sdk.directory,
        None,
    )

    assert done.returncode == 0, done.stderr
    timed = json.loads(done.stdout.strip().rpartition("\n")[2])
    assert sorted(timed["seconds"]) == sorted(page_names())
    assert all(seconds > 0 for seconds in timed["seconds"].values())


def test_a_throughput_run_times_each_page_from_when_the_sdk_wrote_it(
    tmp_path: Path,
    simulator: Simulator,
    glmocr_bench_environment: Path,
    glmocr_layout_weights: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The SDK's batch command says nothing of when a page is done: the window
    rests on its writing each page as it completes, which only the SDK itself
    shows."""
    # 38 pages with 32 in flight, instead of 300, to keep it short.
    monkeypatch.setattr(measures, "WARM_UP_PAGES", 2)
    monkeypatch.setattr(measures, "MIN_WINDOW_PAGES", 4)
    text_page, math_page = page_names()
    copies = {
        f"page{number:02d}.png": (text_page, math_page)[number % 2]
        for number in range(38)
    }
    repository = _repository(tmp_path)
    engine = tmp_path / "engine.json"
    engine.write_text(json.dumps(ENGINE))
    baseline = Baseline(tmp_path, _dataset(tmp_path, copies), repository)
    said: list[str] = []

    def get(asked: Asked) -> Answer:
        answered = send(f"{simulator.url}{asked.path}")
        return (answered.status, {}, answered.body.decode())

    # The simulator's health and metrics, and a short answer to each page: its
    # echo, the image as text, would take the SDK minutes to format.
    with engine_server(lambda number, asked: reads("Text."), get=get) as proxy:
        code = throughput.run(
            throughput.Arguments(
                engine=engine,
                command="slm-ocr-bench throughput --system glmocr",
                max_num_seqs=2,
                system="glmocr",
                dataset=baseline.dataset,
                run_id="sdk",
                runs=tmp_path / "runs",
            ),
            environ=baseline.environ(proxy.base_url),
            repository=repository,
            say=said.append,
            sample_seconds=0.1,
        )

    assert code == 0, said
    (path,) = baseline.run.path.glob("results/omnidocbench/glmocr/*.json")
    result = ResultFile.model_validate_json(path.read_bytes())
    assert result.throughput is not None
    assert result.throughput.max_workers == 32
    assert result.throughput.window.pages == 38 - 32 - 2
    completed = sorted(
        page.completed_seconds
        for page in result.pages
        if page.completed_seconds is not None
    )
    assert len(completed) == 38
    # Written as each page completed, not all at the end: layout detection takes
    # the pages one at a time, so they are apart.
    assert completed[-1] - completed[0] > 1
    assert completed[20] - completed[0] > 0.25 * (completed[-1] - completed[0])
