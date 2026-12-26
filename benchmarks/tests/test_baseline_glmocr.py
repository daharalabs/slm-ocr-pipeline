"""A run of the GLM-OCR SDK baseline, with a stand-in for the SDK's commands and
for the scorer (5.5).

The runner is the real one. ``test_baseline_glmocr_sdk.py`` runs the SDK itself
against the simulator.
"""

import json
import os
import sys
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator

from conftest import SCHEMA_PATH
from engine_server_support import (
    Answer,
    Asked,
    EngineServer,
    closed_port_url,
    engine_server,
    reads,
)
from glmocr_support import (
    PACKAGES,
    FakeSdk,
    Page,
    dataset_of,
    named,
)
from hub_support import manifest_of
from runner_support import (
    MODAL_ENGINE,
    MODEL,
    SIMULATOR_ENGINE,
    commit_more,
    engine_file,
    head,
)
from slm_ocr_bench import baseline_glmocr, glmocr_sdk, omnidocbench
from slm_ocr_bench.glmocr_sdk import Completed
from slm_ocr_bench.pages import RunDirectory
from slm_ocr_bench.results import BaselineSystem, ResultFile
from test_omnidocbench import StandInScorer

_SCHEMA: Validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text("utf-8")))
PROXY_VALUE = "a-made-up-token-of-the-proxy"
HEADERS = f"Modal-Key: wk-made-up-key\nModal-Secret: {PROXY_VALUE}"


@dataclass
class Made:
    code: int
    said: str
    results: list[Path]
    run: RunDirectory

    def result(self) -> ResultFile:
        (path,) = self.results
        text = path.read_text("utf-8")
        _SCHEMA.validate(json.loads(text))
        return ResultFile.model_validate_json(text)

    def baseline(self) -> BaselineSystem:
        system = self.result().system
        assert isinstance(system, BaselineSystem)
        return system


@dataclass
class Harness:
    tmp_path: Path
    repository: Path
    engine: EngineServer
    dataset: Path
    sdk: FakeSdk = field(default_factory=FakeSdk)
    scorer: StandInScorer = field(default_factory=StandInScorer)
    ready: Callable[[], bool] = lambda: True

    def environ(self, **more: str) -> dict[str, str]:
        return {
            "PATH": os.environ["PATH"],
            "HOME": str(self.tmp_path / "home"),
            "LANG": "en_GB.UTF-8",
            "SLM_OCR_ENGINE_URL": self.engine.base_url,
            "SLM_OCR_MODEL": MODEL,
            "SLM_OCR_ENGINE_HEADERS": HEADERS,
            **more,
        }

    def make(
        self,
        engine: dict[str, Any] = SIMULATOR_ENGINE,
        environ: dict[str, str] | None = None,
        weights: Callable[[], Path] | None = None,
        **arguments: Any,
    ) -> Made:
        arguments = {
            "run_id": "one",
            "dataset": self.dataset,
            "runs": self.tmp_path / "runs",
            # Long enough for a ready engine to be heard on a busy machine; a
            # test of an engine that is not ready gives a short one.
            "gone_timeout": 10,
            "wait_ready": 10,
        } | arguments
        said: list[str] = []
        code = baseline_glmocr.run(
            baseline_glmocr.Arguments(
                engine=engine_file(self.tmp_path, engine),
                command="slm-ocr-bench baseline-glmocr",
                **arguments,
            ),
            environ=environ or self.environ(),
            repository=self.repository,
            say=said.append,
            execute=self.sdk,
            scorer=lambda run: self.scorer,
            weights=weights or (lambda: self.tmp_path / "weights"),
        )
        return self.made(code, said, str(arguments["run_id"]))

    def diagnose(self, run_id: str = "one", runs: Path | None = None) -> Made:
        said: list[str] = []
        code = baseline_glmocr.diagnose(
            omnidocbench.ScoreArguments(
                run_id=run_id,
                command=f"slm-ocr-bench score --run-id {run_id} "
                "--unmerged-formula-numbers",
                runs=runs or self.tmp_path / "runs",
                dataset=self.dataset,
            ),
            environ=self.environ(),
            repository=self.repository,
            say=said.append,
            execute=self.sdk,
            scorer=lambda run: self.scorer,
        )
        return self.made(code, said, f"{run_id}-unmerged")

    def made(self, code: int, said: list[str], run_id: str) -> Made:
        run = RunDirectory(self.tmp_path / "runs" / run_id)
        results = sorted((run.path / "results").rglob("*.json"))
        return Made(code, "\n".join(said), results, run)


def _reads(number: int, asked: Asked) -> Answer:
    return reads("unused: the SDK is a stand-in")


@pytest.fixture
def harness(tmp_path: Path, repository: Path) -> Generator[Harness]:
    made: list[Harness] = []

    def answered(asked: Asked) -> Answer:
        return (200 if made[0].ready() else 503, {}, "")

    with engine_server(_reads, get=answered) as engine:
        dataset = dataset_of(tmp_path / "dataset", named(3))
        made.append(Harness(tmp_path, repository, engine, dataset))
        yield made[0]


def predictions(made: Made) -> dict[str, str]:
    return {
        path.name: path.read_text("utf-8")
        for path in sorted(made.run.predictions.iterdir())
    }


def outcomes(made: Made) -> list[tuple[str, str]]:
    return [(page.name, page.outcome) for page in made.result().pages]


def test_a_run_writes_the_sdks_markdown_and_a_result_file(harness: Harness) -> None:
    made = harness.make()

    assert made.code == 0, made.said
    assert predictions(made) == {
        "page0.md": "page0.png\n",
        "page1.md": "page1.png\n",
        "page2.md": "page2.png\n",
    }
    result = made.result()
    assert result.system.name == "glmocr"
    system = made.baseline()
    assert system.version == "0.1.5"
    assert system.layout_model_revision == "e4f489dc536556fc1be02b973ba06756e0d4a2ac"
    assert system.configuration["sdk_commit"] == (
        "98ef9846c7045774ff5391a50139e5cbe2850b54"
    )
    assert system.configuration["packages"] == PACKAGES
    assert system.configuration["where_to_send"] == [
        "pipeline.layout.device",
        "pipeline.layout.model_dir",
        "pipeline.maas.api_url",
        "pipeline.maas.enabled",
        "pipeline.ocr_api.api_url",
        "pipeline.ocr_api.headers",
        "pipeline.ocr_api.model",
    ]
    assert system.configuration["transport"] == []
    effective: Any = system.configuration["effective"]
    assert effective["pipeline"]["maas"] == {"enabled": False}
    assert effective["pipeline"]["ocr_api"] == {
        "model": MODEL,
        "verify_ssl": False,
        "connect_timeout": 30,
    }
    assert "model_dir" not in effective["pipeline"]["layout"]
    assert effective["pipeline"]["layout"]["device"] == "cpu"
    assert [(page.name, page.outcome, page.seconds) for page in result.pages] == [
        (name, "succeeded", None) for name in named(3)
    ]
    assert result.failures.failed_requests == 0
    assert result.failures.unfinished_pages == 0
    assert result.failures.terminal == {}
    assert result.run.diagnostic is None
    assert result.elapsed is not None
    assert result.predictions_sha256 is not None
    raw = made.run.path / "raw"
    assert sorted(path.name for path in raw.iterdir()) == [
        "page0.json",
        "page1.json",
        "page2.json",
    ]


def test_the_sdk_runs_as_the_batch_command_self_hosted_with_an_empty_env_file(
    harness: Harness,
) -> None:
    made = harness.make()

    assert made.code == 0, made.said
    configure, parse = harness.sdk.runs
    sdk = made.run.path / "sdk"
    assert parse.command == [
        "uv",
        "run",
        "--project",
        str(harness.repository / "benchmarks" / "envs" / "glmocr"),
        "--locked",
        "glmocr",
        "parse",
        str(sdk / "staging"),
        "--output",
        str(sdk / "output"),
        "--config",
        str(sdk / "config.yaml"),
        "--mode",
        "selfhosted",
        "--env-file",
        str(sdk / "empty.env"),
    ]
    assert (sdk / "empty.env").read_bytes() == b""
    assert parse.directory == configure.directory == sdk


def test_directories_given_relative_reach_the_sdk_whole(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The SDK runs in the run directory, so a relative path would be taken from
    # there.
    monkeypatch.chdir(harness.tmp_path)
    given: list[str] = []
    harness.sdk.before_parse = lambda number: given.extend(
        part
        for part in harness.sdk.runs[-1].command[7:]
        if part not in ("--output", "--config", "--mode", "--env-file", "selfhosted")
    )

    made = harness.make(runs=Path("runs"))

    assert made.code == 0, made.said
    assert len(given) == 4
    for path in given:
        assert Path(path).is_absolute()
    harness.sdk.reformatted = None
    diagnosed = harness.diagnose(runs=Path("runs"))
    assert diagnosed.code == 0, diagnosed.said
    reformat = harness.sdk.runs[-1].command
    for flag in ("--raw", "--output"):
        assert Path(reformat[reformat.index(flag) + 1]).is_absolute()


def test_a_layout_model_directory_given_relative_is_read_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(glmocr_sdk, "LAYOUT", manifest_of({"config.json": b"{}"}))
    directory = glmocr_sdk.layout_dir(Path("models"))
    directory.mkdir(parents=True)
    (directory / "config.json").write_bytes(b"{}")

    assert glmocr_sdk.check_layout(Path("models")) == tmp_path.resolve() / directory


def test_the_sdk_gets_no_variable_but_those_the_runner_names(
    harness: Harness,
) -> None:
    environ = harness.environ(
        ZHIPU_API_KEY="the-vendors-key",
        GLMOCR_API_KEY="the-vendors-old-key",
        GLMOCR_MODE="maas",
        GLMOCR_OCR_API_URL="http://elsewhere.invalid/",
        HTTPS_PROXY="http://proxy.invalid:3128",
        AWS_ACCESS_KEY_ID="another-service",
        TMPDIR=str(harness.tmp_path),
        LC_ALL="C",
    )

    made = harness.make(environ=environ)

    assert made.code == 0, made.said
    for run in harness.sdk.runs:
        assert sorted(run.environment) == [
            "HF_HUB_DISABLE_TELEMETRY",
            "HF_HUB_OFFLINE",
            "HOME",
            "LANG",
            "LC_ALL",
            "NO_PROXY",
            "PATH",
            "TMPDIR",
            "UV_CACHE_DIR",
            "UV_PYTHON_INSTALL_DIR",
        ]
        assert run.environment["HOME"] == str(made.run.path / "sdk" / "home")
        assert run.environment["HF_HUB_OFFLINE"] == "1"
        assert run.environment["NO_PROXY"] == "*"


class GarblingSdk(FakeSdk):
    """A stand-in that leaves the second page's raw JSON cut short."""

    def __call__(
        self,
        command: Sequence[str],
        environment: Mapping[str, str],
        directory: Path,
        stdin: str | None,
    ) -> Completed:
        done = super().__call__(command, environment, directory, stdin)
        if "parse" in command:
            output = Path(command[command.index("--output") + 1])
            (output / "0001" / "0001_model.json").write_text("[")
        return done


def test_a_chunks_failed_requests_are_kept_though_a_page_cannot_be_judged(
    harness: Harness,
) -> None:
    harness.sdk = GarblingSdk(
        pages=lambda name, attempt: Page(
            failed_requests=2 if name == "page0.png" else 0
        )
    )

    with pytest.raises(json.JSONDecodeError):
        harness.make()

    kept = harness.tmp_path / "runs" / "one" / "failed-requests.json"
    assert json.loads(kept.read_text("utf-8"))["count"] == 2


def test_the_token_is_in_the_runs_configuration_alone_which_its_owner_reads(
    harness: Harness,
) -> None:
    harness.sdk.pages = lambda name, attempt: Page(
        failed_requests=1 if attempt == 1 else 0
    )

    made = harness.make()

    assert made.code == 0, made.said
    config = made.run.path / "sdk" / "config.yaml"
    assert PROXY_VALUE in config.read_text("utf-8")
    assert config.stat().st_mode & 0o777 == 0o600
    holding = [
        path
        for path in harness.tmp_path.rglob("*")
        if path.is_file()
        and path != harness.tmp_path / "engine.json"
        and PROXY_VALUE.encode() in path.read_bytes()
    ]
    assert holding == [config]
    assert PROXY_VALUE not in made.said


def test_the_chunk_log_is_kept_without_the_engines_address_or_the_token(
    harness: Harness,
) -> None:
    # As the SDK names the engine when it cannot reach it, which on Modal is the
    # workspace's name, and as a library could quote a header.
    url = f"{harness.engine.base_url}/v1/chat/completions"
    harness.sdk.logs = (
        f"Failed to connect to API server at {url}",
        f"Request headers: {{'Modal-Secret': '{PROXY_VALUE}'}}",
    )

    made = harness.make()

    assert made.code == 0, made.said
    (log,) = (made.run.path / "sdk" / "logs").iterdir()
    text = log.read_text("utf-8")
    assert "Failed to connect to API server at <redacted>" in text
    assert "Request headers: {'<redacted>': '<redacted>'}" in text
    assert url not in text
    assert harness.engine.base_url not in text
    assert PROXY_VALUE not in text


def test_an_engine_over_tls_is_verified_as_a_transport_change(
    harness: Harness,
) -> None:
    made = harness.make(
        environ=harness.environ(SLM_OCR_ENGINE_URL="https://engine.invalid/v"),
        wait_ready=0.5,
    )

    # The stand-in engine is not there: the run stops at its readiness.
    assert made.code == 1
    (configure,) = harness.sdk.runs
    changes = json.loads(configure.stdin or "")
    assert changes["pipeline.ocr_api.api_url"] == (
        "https://engine.invalid:443/v/v1/chat/completions"
    )
    assert changes["pipeline.ocr_api.verify_ssl"] is True
    assert changes["pipeline.ocr_api.headers"] == {
        "Modal-Key": "wk-made-up-key",
        "Modal-Secret": PROXY_VALUE,
    }


@pytest.mark.parametrize(
    ("url", "called"),
    [
        ("http://engine.invalid", "http://engine.invalid:80/v1/chat/completions"),
        ("http://127.0.0.1:8000/", "http://127.0.0.1:8000/v1/chat/completions"),
        ("https://[::1]", "https://[::1]:443/v1/chat/completions"),
    ],
)
def test_the_engines_port_is_written_in_its_url(url: str, called: str) -> None:
    assert glmocr_sdk.api_url(url) == called


def _cloud_on(made: dict[str, Any]) -> dict[str, Any]:
    made["pipeline"]["maas"]["enabled"] = True
    return made


def _another_key(made: dict[str, Any]) -> dict[str, Any]:
    made["pipeline"]["max_workers"] = 1
    return made


def _another_type(made: dict[str, Any]) -> dict[str, Any]:
    made["pipeline"]["result_formatter"]["enable_merge_formula_numbers"] = 1
    return made


def _no_headers(made: dict[str, Any]) -> dict[str, Any]:
    made["pipeline"]["ocr_api"]["headers"] = {}
    return made


def _another_engine(made: dict[str, Any]) -> dict[str, Any]:
    made["pipeline"]["ocr_api"]["api_url"] = "http://elsewhere.invalid/"
    return made


def _no_cloud_section(made: dict[str, Any]) -> dict[str, Any]:
    del made["pipeline"]["maas"]
    return made


def _set(
    section: str, key: str, value: object
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def made_of_it(made: dict[str, Any]) -> dict[str, Any]:
        made["pipeline"][section][key] = value
        return made

    return made_of_it


@pytest.mark.parametrize(
    ("made_of_it", "said"),
    [
        (_cloud_on, "the SDK's cloud mode is on"),
        (
            _another_key,
            "differs from the shipped one in more than the keys the run "
            "changes: pipeline.max_workers",
        ),
        (_another_type, "pipeline.result_formatter.enable_merge_formula_numbers"),
        (_no_headers, "the SDK's pipeline.ocr_api.headers is not the run's"),
        (_another_engine, "the SDK's pipeline.ocr_api.api_url is not the run's"),
        (_no_cloud_section, "no section pipeline.maas"),
        (
            _set("maas", "api_url", "https://vendor.example/api"),
            "the SDK's pipeline.maas.api_url is not the run's",
        ),
        (
            _set("layout", "device", "cuda"),
            "the SDK's pipeline.layout.device is not the run's",
        ),
        (
            _set("layout", "model_dir", "PaddlePaddle/another"),
            "the SDK's pipeline.layout.model_dir is not the run's",
        ),
    ],
    ids=[
        "cloud on",
        "a model setting",
        "a type",
        "no headers",
        "another engine",
        "no section",
        "the vendor's address",
        "another device",
        "other weights",
    ],
)
def test_an_effective_configuration_other_than_the_one_meant_is_refused(
    harness: Harness,
    made_of_it: Callable[[dict[str, Any]], dict[str, Any]],
    said: str,
) -> None:
    harness.sdk.effective = lambda made: made_of_it(json.loads(json.dumps(made)))

    made = harness.make()

    assert made.code == 1
    assert said in made.said
    assert harness.sdk.chunks == []
    assert PROXY_VALUE not in made.said


def test_an_engine_over_tls_that_is_not_verified_is_refused(
    harness: Harness,
) -> None:
    harness.sdk.effective = lambda made: _set("ocr_api", "verify_ssl", False)(
        json.loads(json.dumps(made))
    )

    made = harness.make(
        environ=harness.environ(SLM_OCR_ENGINE_URL="https://engine.invalid/v"),
    )

    assert made.code == 1
    assert "the SDK's pipeline.ocr_api.verify_ssl is not the run's" in made.said


def test_another_release_of_the_sdk_is_refused(harness: Harness) -> None:
    harness.sdk.version = "0.1.6"

    made = harness.make()

    assert made.code == 1
    assert "the installed SDK is 0.1.6, not 0.1.5" in made.said
    assert harness.sdk.chunks == []


def test_a_driver_that_fails_says_why_without_the_token(harness: Harness) -> None:
    harness.sdk.driver_fails = f"KeyError: {PROXY_VALUE} at {harness.engine.base_url}"

    made = harness.make()

    assert made.code == 1
    assert "the SDK's driver exited 1" in made.said
    assert "KeyError: <redacted> at <redacted>" in made.said


def test_a_driver_that_answers_badly_is_refused_without_quoting_it(
    harness: Harness,
) -> None:
    harness.sdk.answered = json.dumps({"version": PROXY_VALUE})

    made = harness.make()

    assert made.code == 1
    assert "the SDK's driver answered badly at" in made.said
    assert PROXY_VALUE not in made.said


def test_settings_that_cannot_be_used_are_said(harness: Harness) -> None:
    environ = harness.environ()
    del environ["SLM_OCR_ENGINE_URL"]

    made = harness.make(environ=environ)

    assert made.code == 1
    assert "SLM_OCR_ENGINE_URL) is required" in made.said


def test_settings_of_the_pipeline_alone_do_not_apply(harness: Harness) -> None:
    made = harness.make(
        environ=harness.environ(
            SLM_OCR_CONCURRENCY="not a number", SLM_OCR_PROFILE="no-such-profile"
        )
    )

    assert made.code == 0, made.said


def test_missing_layout_weights_stop_the_run_before_the_sdk(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    said: list[str] = []

    code = baseline_glmocr.run(
        baseline_glmocr.Arguments(
            engine=engine_file(harness.tmp_path, SIMULATOR_ENGINE),
            command="slm-ocr-bench baseline-glmocr",
            dataset=harness.dataset,
            runs=harness.tmp_path / "runs",
        ),
        environ=harness.environ(SLM_OCR_MODELS_DIR=str(harness.tmp_path / "models")),
        repository=harness.repository,
        say=said.append,
        execute=harness.sdk,
        scorer=lambda run: harness.scorer,
    )

    assert code == 1
    assert "just bench-fetch glmocr-layout" in "\n".join(said)
    assert str(harness.tmp_path / "models") in "\n".join(said)
    assert harness.sdk.runs == []


def test_without_uv_the_run_stops_before_the_sdk(harness: Harness) -> None:
    made = harness.make(environ=harness.environ(PATH=str(harness.tmp_path)))

    assert made.code == 1
    assert "uv is not on PATH" in made.said
    assert harness.sdk.runs == []


def test_a_command_runs_with_its_environment_and_input_alone(tmp_path: Path) -> None:
    program = (
        "import os, sys; print(sys.stdin.read(), os.environ.get('NAMED'), "
        "os.environ.get('HOME'), os.getcwd()); print('said', file=sys.stderr)"
    )

    done = glmocr_sdk.execute(
        [sys.executable, "-c", program], {"NAMED": "yes"}, tmp_path, "given"
    )

    assert done.returncode == 0
    assert done.stdout == f"given yes None {tmp_path.resolve()}\n"
    assert done.stderr == "said\n"


def test_a_command_that_cannot_be_run_is_refused(tmp_path: Path) -> None:
    with pytest.raises(glmocr_sdk.SdkError, match="cannot run"):
        glmocr_sdk.execute([str(tmp_path / "absent")], {}, tmp_path, None)


def test_pages_go_to_the_sdk_in_chunks_each_after_the_engine_answers(
    harness: Harness,
) -> None:
    asked_before: list[int] = []
    harness.sdk.before_parse = lambda number: asked_before.append(
        len(harness.engine.asked)
    )

    made = harness.make(chunk_size=2)

    assert made.code == 0, made.said
    assert harness.sdk.chunks == [["page0.png", "page1.png"], ["page2.png"]]
    assert asked_before == [1, 2]
    assert [asked.path for asked in harness.engine.asked] == ["/health", "/health"]
    logs = sorted((made.run.path / "sdk" / "logs").iterdir())
    assert [path.name for path in logs] == ["chunk-0001.log", "chunk-0002.log"]
    assert "All done!" in logs[0].read_text("utf-8")


def test_a_page_with_a_failed_request_is_parsed_again_in_a_later_chunk(
    harness: Harness,
) -> None:
    harness.sdk.pages = lambda name, attempt: Page(
        failed_requests=2 if (name, attempt) == ("page0.png", 1) else 0
    )

    made = harness.make(chunk_size=2)

    assert made.code == 0, made.said
    assert harness.sdk.chunks == [
        ["page0.png", "page1.png"],
        ["page2.png", "page0.png"],
    ]
    assert outcomes(made) == [(name, "succeeded") for name in named(3)]
    failures = made.result().failures
    assert failures.failed_requests == 2
    assert failures.retried == {"failed_request": 1}
    assert failures.unfinished_pages == 0
    assert "2 failed requests" in made.said


def test_a_page_given_up_on_predicts_what_the_sdk_last_wrote_of_it(
    harness: Harness,
) -> None:
    harness.sdk.pages = lambda name, attempt: (
        Page(failed_requests=1, markdown=f"most of the page, try {attempt}\n")
        if name == "page1.png"
        else Page()
    )

    made = harness.make()

    assert made.code == 0, made.said
    assert harness.sdk.chunks == [named(3), ["page1.png"], ["page1.png"]]
    assert predictions(made)["page1.md"] == "most of the page, try 3\n"
    # Scored, and still not a success.
    assert outcomes(made)[1] == ("page1.png", "failed")
    failures = made.result().failures
    assert failures.failed_requests == 3
    assert failures.retried == {"failed_request": 3}
    assert failures.terminal == {"retries_exhausted": 1}
    assert failures.unfinished_pages == 1
    assert (made.run.path / "raw" / "page1.json").is_file()


def test_a_page_the_sdk_last_wrote_nothing_of_predicts_nothing(
    harness: Harness,
) -> None:
    harness.sdk.pages = lambda name, attempt: (
        Page()
        if name != "page1.png"
        else Page(failed_requests=1, markdown="a part\n")
        if attempt < 3
        else Page(loaded=False)
    )

    made = harness.make()

    assert made.code == 0, made.said
    assert predictions(made)["page1.md"] == ""
    assert not (made.run.path / "raw" / "page1.json").exists()


def test_a_page_parsed_again_keeps_no_raw_json_of_its_earlier_parse(
    harness: Harness,
) -> None:
    harness.make()
    commit_more(harness.repository)
    harness.sdk.pages = lambda name, attempt: (
        Page(loaded=False) if name == "page1.png" else Page()
    )

    made = harness.make(reparse=True)

    assert made.code == 0, made.said
    assert not (made.run.path / "raw" / "page1.json").exists()


@pytest.mark.parametrize(
    ("page", "predicted"),
    [
        (Page(markdown=""), ""),
        (Page(loaded=False), ""),
        # What it wrote before the save failed is what it wrote.
        (Page(saved=False), "page0.png\n"),
    ],
    ids=["an empty result", "not loaded", "not saved"],
)
def test_a_page_with_no_output_is_counted(
    harness: Harness, page: Page, predicted: str
) -> None:
    harness.sdk.pages = lambda name, attempt: page if name == "page0.png" else Page()

    made = harness.make()

    assert made.code == 0, made.said
    assert predictions(made)["page0.md"] == predicted
    assert outcomes(made) == [
        ("page0.png", "failed"),
        ("page1.png", "succeeded"),
        ("page2.png", "succeeded"),
    ]
    failures = made.result().failures
    assert failures.retried == {"no_output": 3}
    assert failures.unfinished_pages == 1
    assert failures.failed_requests == 0


@pytest.mark.parametrize(
    "page",
    [Page(failed_layout=True), Page(unrecognised=True)],
    ids=["layout detection failed", "a region no line of the log names"],
)
def test_a_page_with_a_region_that_was_not_read_is_not_done(
    harness: Harness, page: Page
) -> None:
    harness.sdk.pages = lambda name, attempt: page if attempt == 1 else Page()

    made = harness.make()

    assert made.code == 0, made.said
    assert made.result().failures.retried == {"failed_request": 3}


def test_a_failed_page_after_one_the_sdk_could_not_load_is_the_one_put_back(
    harness: Harness,
) -> None:
    # The SDK numbers the pages it loaded, so the second page it names is the
    # third it was given.
    def pages(name: str, attempt: int) -> Page:
        if attempt > 1:
            return Page()
        if name == "page0.png":
            return Page(loaded=False)
        return Page(failed_requests=1 if name == "page2.png" else 0)

    harness.sdk.pages = pages

    made = harness.make()

    assert made.code == 0, made.said
    assert harness.sdk.chunks == [named(3), ["page0.png", "page2.png"]]


def test_a_second_run_parses_nothing_again(harness: Harness) -> None:
    first = harness.make()

    second = harness.make()

    assert second.code == 0, second.said
    assert len(harness.sdk.chunks) == 1
    assert "0 pages to parse, 3 kept" in second.said
    assert second.result().predictions_sha256 == first.result().predictions_sha256


def test_an_engine_that_is_gone_stops_the_run_and_counts_no_try(
    harness: Harness,
) -> None:
    def pages(name: str, attempt: int) -> Page:
        gone = name == "page1.png" and attempt == 1
        return Page(failed_requests=1 if gone else 0)

    harness.sdk.pages = pages
    parsed: list[int] = []

    def answered() -> bool:
        return not harness.sdk.chunks or bool(parsed)

    harness.ready = answered

    stopped = harness.make(gone_timeout=0.5)

    assert stopped.code == 1
    assert "the engine stopped answering ready" in stopped.said
    assert "1 pages remain" in stopped.said
    assert stopped.run.record("page1.png") is None
    assert stopped.results == []

    parsed.append(1)
    resumed = harness.make()

    assert resumed.code == 0, resumed.said
    assert harness.sdk.chunks[-1] == ["page1.png"]
    result = resumed.result()
    assert result.failures.retried == {}
    assert result.failures.unfinished_pages == 0
    assert result.failures.failed_requests == 1


def test_an_engine_that_is_not_ready_is_not_sent_a_chunk(harness: Harness) -> None:
    harness.ready = lambda: False

    made = harness.make(wait_ready=0.5)

    assert made.code == 1
    assert "the engine was not ready" in made.said
    assert "3 pages remain" in made.said
    assert harness.sdk.chunks == []


def test_an_engine_that_refuses_the_readiness_question_stops_the_run(
    harness: Harness,
) -> None:
    made = harness.make(
        environ=harness.environ(SLM_OCR_ENGINE_URL=closed_port_url()),
        wait_ready=0.5,
    )

    assert made.code == 1
    assert "the engine was not ready" in made.said
    assert harness.sdk.chunks == []


def test_an_sdk_that_does_not_run_stops_the_run_and_counts_no_try(
    harness: Harness,
) -> None:
    harness.sdk.parse_fails = lambda number: Completed(
        1, "", "Error: Failed to connect to API server"
    )

    made = harness.make()

    assert made.code == 1
    assert "the SDK did not run: it exited 1" in made.said
    assert "chunk-0001.log" in made.said
    assert made.run.records() == []
    assert len(harness.sdk.chunks) == 1


def test_a_chunk_with_no_page_done_stops_the_run(harness: Harness) -> None:
    dataset = dataset_of(harness.tmp_path / "six", named(6))
    harness.sdk.pages = lambda name, attempt: Page(failed_requests=1)

    made = harness.make(dataset=dataset)

    assert made.code == 1
    assert "no page of a chunk was done" in made.said
    assert "6 pages remain" in made.said
    assert made.run.records() == []
    assert len(harness.sdk.chunks) == 1


def test_pages_that_stopped_a_run_are_given_up_when_it_is_resumed(
    harness: Harness,
) -> None:
    dataset = dataset_of(harness.tmp_path / "six", named(6))
    harness.sdk.pages = lambda name, attempt: Page(failed_requests=1)
    stopped = harness.make(dataset=dataset)

    resumed = harness.make(dataset=dataset)

    assert stopped.code == 1
    assert resumed.code == 0, resumed.said
    assert [len(chunk) for chunk in harness.sdk.chunks] == [6, 6, 6, 6]
    assert outcomes(resumed) == [(name, "failed") for name in named(6)]
    assert resumed.result().failures.unfinished_pages == 6


def test_pages_that_stopped_a_run_are_parsed_after_the_others(
    harness: Harness,
) -> None:
    dataset = dataset_of(harness.tmp_path / "twelve", named(12))
    # An engine that answers ready and refuses every request.
    harness.sdk.pages = lambda name, attempt: Page(failed_requests=1)
    harness.make(dataset=dataset, chunk_size=6)

    again = harness.make(dataset=dataset, chunk_size=6)

    assert again.code == 1
    assert "no page of a chunk was done" in again.said
    assert harness.sdk.chunks[1] == named(12)[6:]
    # So the engine is found out before a page is given up for it.
    assert again.run.records() == []


def test_the_pages_a_chunk_was_abandoned_before_count_no_try(
    harness: Harness,
) -> None:
    dataset = dataset_of(harness.tmp_path / "six", named(6))
    # Each chunk stops after its first page, with the engine ready again.
    harness.sdk.stops_at = lambda index, name: index == 1

    made = harness.make(dataset=dataset)

    assert made.code == 0, made.said
    assert [len(chunk) for chunk in harness.sdk.chunks] == [6, 5, 4, 3, 2, 1]
    assert outcomes(made) == [(name, "succeeded") for name in named(6)]
    failures = made.result().failures
    assert failures.retried == {}
    assert failures.unfinished_pages == 0


def test_a_page_that_stops_the_sdk_every_time_is_given_up_on_alone(
    harness: Harness,
) -> None:
    # The first page of the set, so that no page of its chunk is written.
    harness.sdk.stops_at = lambda index, name: name == "page0.png"

    made = harness.make()

    assert made.code == 0, made.said
    assert outcomes(made) == [
        ("page0.png", "failed"),
        ("page1.png", "succeeded"),
        ("page2.png", "succeeded"),
    ]
    assert predictions(made)["page0.md"] == ""
    failures = made.result().failures
    assert failures.retried == {"no_output": 3}
    assert failures.unfinished_pages == 1
    # With the others once, then alone: twice more for no try, so that an
    # interruption is not taken for the page's fault, and three tries.
    assert harness.sdk.chunks == [
        named(3),
        ["page0.png"],
        ["page1.png"],
        ["page2.png"],
        *[["page0.png"]] * 4,
    ]


def test_pages_tried_before_do_not_stop_a_run_alone(harness: Harness) -> None:
    dataset = dataset_of(harness.tmp_path / "six", named(6))
    # Four fail at first, fewer than stop a run; then they fail alone in a chunk.
    harness.sdk.pages = lambda name, attempt: Page(
        failed_requests=0 if name in ("page4.png", "page5.png") else 1
    )

    made = harness.make(dataset=dataset)

    assert made.code == 0, made.said
    assert [len(chunk) for chunk in harness.sdk.chunks] == [6, 4, 4]
    assert made.result().failures.unfinished_pages == 4


def test_pages_parsed_at_another_commit_are_not_parsed_again_unasked(
    harness: Harness,
) -> None:
    harness.make()
    parsed_at = head(harness.repository)
    commit_more(harness.repository)

    refused = harness.make()
    again = harness.make(reparse=True)

    assert refused.code == 1
    assert parsed_at in refused.said
    assert "--reparse" in refused.said
    assert again.code == 0, again.said
    assert len(harness.sdk.chunks) == 2


def test_failed_requests_of_another_configuration_are_not_counted(
    harness: Harness,
) -> None:
    harness.sdk.pages = lambda name, attempt: Page(
        failed_requests=1 if attempt == 1 else 0
    )
    assert harness.make().result().failures.failed_requests == 3
    commit_more(harness.repository)

    made = harness.make(reparse=True)

    assert made.code == 0, made.said
    assert made.result().failures.failed_requests == 0


def test_a_modal_run_of_a_fixture_is_not_written_under_the_repository(
    harness: Harness,
) -> None:
    made = harness.make(engine=MODAL_ENGINE)

    assert made.code == 0, made.said
    assert made.result().engine.kind == "modal"
    assert not list(harness.repository.rglob("*.json"))


def test_a_run_of_the_baseline_can_be_scored_again(harness: Harness) -> None:
    first = harness.make().result()
    said: list[str] = []

    code = omnidocbench.score(
        omnidocbench.ScoreArguments(
            run_id="one",
            command="slm-ocr-bench score --run-id one",
            runs=harness.tmp_path / "runs",
            dataset=harness.dataset,
        ),
        environ={},
        repository=harness.repository,
        say=said.append,
        scorer=lambda run: harness.scorer,
    )

    assert code == 0, said
    again = harness.made(code, said, "one").result()
    assert (again.system, again.failures) == (first.system, first.failures)


def _unmerge(text: str, settings: dict[str, Any]) -> str:
    merged = settings["enable_merge_formula_numbers"]
    return text if merged else f"unmerged {text}"


def test_the_diagnostic_formats_the_raw_json_again_with_merging_off(
    harness: Harness,
) -> None:
    harness.sdk.pages = lambda name, attempt: Page(
        failed_requests=1 if name == "page1.png" else 0
    )
    harness.sdk.reformatted = _unmerge
    run = harness.make().result()

    made = harness.diagnose()

    assert made.code == 0, made.said
    assert predictions(made) == {
        "page0.md": "unmerged page0.png\n",
        # Given up on, and formatted as the others are.
        "page1.md": "unmerged page1.png\n",
        "page2.md": "unmerged page2.png\n",
    }
    result = made.result()
    assert result.run.id == "one-unmerged"
    assert result.run.diagnostic is not None
    assert "formula-number merging off" in result.run.diagnostic
    assert "run one" in result.run.diagnostic
    effective: Any = made.baseline().configuration["effective"]
    assert effective["pipeline"]["result_formatter"] == {
        "enable_merge_formula_numbers": False
    }
    assert result.failures == run.failures
    assert result.elapsed is None
    assert result.predictions_sha256 != run.predictions_sha256
    assert result.run.commands == (
        *run.run.commands,
        "slm-ocr-bench score --run-id one --unmerged-formula-numbers",
    )
    # The run's own predictions are as the SDK made them.
    original = harness.tmp_path / "runs" / "one" / "predictions" / "page0.md"
    assert original.read_text("utf-8") == "page0.png\n"


def test_the_diagnostic_can_be_made_again(harness: Harness) -> None:
    harness.make()
    harness.diagnose()

    made = harness.diagnose()

    assert made.code == 0, made.said
    assert len(made.results) == 1


def test_no_diagnostic_is_made_if_the_raw_json_does_not_give_the_predictions(
    harness: Harness,
) -> None:
    harness.make()
    harness.sdk.reformatted = lambda text, settings: f"other {text}"

    made = harness.diagnose()

    assert made.code == 1
    assert "does not give the predictions of the run" in made.said
    assert "page0.png" in made.said
    assert made.results == []


def test_a_diagnostic_is_not_made_of_a_diagnostic(harness: Harness) -> None:
    harness.make()
    harness.diagnose()

    made = harness.diagnose(run_id="one-unmerged")

    assert made.code == 1
    assert "not a run of the SDK baseline" in made.said


def test_the_baseline_is_not_run_over_a_diagnostic(harness: Harness) -> None:
    harness.sdk.reformatted = _unmerge
    harness.make()
    harness.diagnose()

    made = harness.make(run_id="one-unmerged")

    assert made.code == 1
    assert "holds a diagnostic" in made.said
    assert len(harness.sdk.chunks) == 1
    assert made.result().run.diagnostic is not None
    assert predictions(made)["page0.md"] == "unmerged page0.png\n"


def test_a_diagnostic_does_not_remove_a_run_of_its_name(harness: Harness) -> None:
    harness.sdk.reformatted = _unmerge
    harness.make()
    run = harness.make(run_id="one-unmerged")

    made = harness.diagnose()

    assert made.code == 1
    assert "not a diagnostic, so it is not removed" in made.said
    assert made.run.records() == run.run.records()
    assert predictions(made) == predictions(run)
    assert made.result().run.diagnostic is None


def test_a_diagnostic_that_was_interrupted_can_be_made_again(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.make()
    with monkeypatch.context() as patched:

        def interrupted(*arguments: object) -> None:
            raise KeyboardInterrupt

        patched.setattr(RunDirectory, "count_failed_requests", interrupted)
        with pytest.raises(KeyboardInterrupt):
            harness.diagnose()

    made = harness.diagnose()

    assert made.code == 0, made.said
    assert made.result().run.diagnostic is not None
