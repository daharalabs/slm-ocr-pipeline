"""The writer leaves no secret of a run in anything it writes."""

import base64
import json
import platform
from pathlib import Path
from typing import Any

import pytest

from slm_ocr.pipeline.config import PipelineConfig
from slm_ocr.pipeline.report import described
from slm_ocr_bench.results import (
    ResultFile,
    SecretFoundError,
    Secrets,
    Writer,
    recorded_command,
)

type Run = dict[str, Any]

# Made up. The host of a Modal URL names the workspace.
PROXY_VALUE = "planted-token-9f8e7d6c5b4a"
PROXY_ID = "planted-id-0a1b2c3d4e5f"
HOST = "someone--example-app-serve.modal.run"
ENGINE_URL = f"https://{HOST}"
HEADERS = {"Modal-Key": PROXY_ID, "Modal-Secret": PROXY_VALUE}
SECRETS = Secrets(engine_url=ENGINE_URL, headers=HEADERS)
PLANTED = (PROXY_VALUE, PROXY_ID, HOST, "Modal-Key", "Modal-Secret")


def pipeline_config() -> PipelineConfig:
    return PipelineConfig.model_validate(
        {
            "engine": {
                "base_url": ENGINE_URL,
                "model": "glm-ocr",
                "headers": HEADERS,
            },
            "recognition": {"profile": "glm-ocr", "max_tokens": 4096},
        }
    )


def result_of(document: Run) -> ResultFile:
    return ResultFile.model_validate_json(json.dumps(document))


def written_files(folder: Path) -> list[Path]:
    return [path for path in folder.rglob("*") if path.is_file()]


def assert_holds_nothing_planted(text: str) -> None:
    for planted in PLANTED:
        assert planted.casefold() not in text.casefold(), planted


def test_a_run_with_a_token_and_the_engines_url_is_written_without_them(
    accuracy_run: Run, tmp_path: Path
) -> None:
    # The configuration as the parse report holds it: it masks the headers'
    # values, and names the headers and the URL.
    accuracy_run["system"]["configuration"] = described(pipeline_config())
    accuracy_run["benchmark"]["scorer"]["configuration"] = {
        "quick_match": True,
        "proxy": {"headers": HEADERS},
        "steps": [{"api_url": ENGINE_URL, "api_key": PROXY_VALUE, "workers": 2}],
    }
    log = (
        f"POST {ENGINE_URL}/v1/chat/completions\n"
        f"modal-key: {PROXY_ID}\n"
        f"MODAL-SECRET: {PROXY_VALUE}\n"
        f"connecting to {HOST.upper()}:443\n"
        "parsed one.png in 1.0 s\n"
    )
    writer = Writer(SECRETS)

    path = writer.write_result(result_of(accuracy_run), tmp_path / "results")
    writer.write_log(log, tmp_path / "run" / "engine.log")

    assert_holds_nothing_planted(path.read_text(encoding="utf-8"))
    logged = (tmp_path / "run" / "engine.log").read_text(encoding="utf-8")
    assert_holds_nothing_planted(logged)
    assert logged == (
        "POST <redacted>/v1/chat/completions\n"
        "<redacted>: <redacted>\n"
        "<redacted>: <redacted>\n"
        "connecting to <redacted>:443\n"
        "parsed one.png in 1.0 s\n"
    )
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["benchmark"]["scorer"]["configuration"] == {
        "quick_match": True,
        "steps": [{"workers": 2}],
    }


def test_only_keys_that_name_a_header_a_key_a_token_or_a_url_are_left_out(
    accuracy_run: Run, tmp_path: Path
) -> None:
    configuration = described(pipeline_config())
    accuracy_run["system"]["configuration"] = configuration

    path = Writer(SECRETS).write_result(result_of(accuracy_run), tmp_path)

    written = json.loads(path.read_text(encoding="utf-8"))["system"]["configuration"]
    expected = json.loads(json.dumps(configuration))
    del expected["engine"]["base_url"]
    del expected["engine"]["headers"]
    del expected["models_dir"]
    # The token limit and the layout model's "header" label are not secrets.
    assert written == expected
    assert written["recognition"]["max_tokens"] == 4096
    assert "header" in written["layout"]["label_mappings"]


@pytest.mark.parametrize(
    "key",
    [
        "headers",
        "extra_headers",
        "auth_header",
        "api_key",
        "apiKey",
        "proxyURLTemplate",
        "HFToken",
        "api-keys",
        "hf_token",
        "client_secret",
        "password",
        "Authorization",
        "api_url",
        "api_host",
        "api_port",
        "base_url",
        "endpoint",
    ],
)
def test_a_key_that_names_a_secret_is_left_out(
    key: str, accuracy_run: Run, tmp_path: Path
) -> None:
    accuracy_run["system"]["configuration"] = {"nested": {key: "anything", "dpi": 200}}

    path = Writer(Secrets()).write_result(result_of(accuracy_run), tmp_path)

    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["system"]["configuration"] == {"nested": {"dpi": 200}}


def _in_a_command(run: Run, secret: str) -> None:
    run["run"]["commands"] = [f"slm-ocr-bench omnidocbench --header {secret}"]


def _in_a_configuration_value(run: Run, secret: str) -> None:
    run["system"]["configuration"] = {"note": f"sent {secret}"}


def _in_a_metric_name(run: Run, secret: str) -> None:
    run["pages"][0]["metrics"] = {secret: 1.0}


def _in_a_page_name(run: Run, secret: str) -> None:
    run["pages"][0]["name"] = secret


def _in_a_failure_kind(run: Run, secret: str) -> None:
    run["failures"]["retried"] = {f"refused by {secret}": 1}


@pytest.mark.parametrize(
    "plant",
    [
        _in_a_command,
        _in_a_configuration_value,
        _in_a_metric_name,
        _in_a_page_name,
        _in_a_failure_kind,
    ],
)
@pytest.mark.parametrize("secret", [*PLANTED, ENGINE_URL, "MODAL-KEY"])
def test_a_file_in_which_a_secret_would_appear_is_refused(
    plant: Any, secret: str, accuracy_run: Run, tmp_path: Path
) -> None:
    plant(accuracy_run, secret)

    with pytest.raises(SecretFoundError) as refused:
        Writer(SECRETS).write_result(result_of(accuracy_run), tmp_path)

    assert written_files(tmp_path) == []
    assert_holds_nothing_planted(str(refused.value))


def test_a_secret_as_a_name_in_a_configuration_is_refused(
    accuracy_run: Run, tmp_path: Path
) -> None:
    # A name that says nothing of a secret, so it is not left out by its words.
    accuracy_run["system"]["configuration"] = {"labels": {HOST: 1}}

    with pytest.raises(SecretFoundError):
        Writer(SECRETS).write_result(result_of(accuracy_run), tmp_path)

    assert written_files(tmp_path) == []


@pytest.mark.parametrize(
    ("secrets", "secret"),
    [
        (Secrets(headers={"Authorization": "Bearer xxxxxxxxxxxx"}), "xxxxxxxxxxxx"),
        (
            Secrets(engine_url="https://user:hunter2-hunter2@engine.test"),
            "hunter2-hunter2",
        ),
        (Secrets(engine_url="https://engine.test/v1?key=xxxxxxxxxxxx"), "xxxxxxxxxxxx"),
        (Secrets(engine_url="http://10.1.2.3:8000/"), "10.1.2.3:8000"),
        # A Modal host's first label names the workspace, and so does its part
        # before "--", which a dashboard's address holds alone.
        (Secrets(engine_url=f"{ENGINE_URL}:8443"), "someone--example-app-serve"),
        (Secrets(engine_url=f"{ENGINE_URL}:8443"), "someone"),
        (Secrets(engine_url="https://our-own-lab.example.test"), "our-own-lab"),
        # A password as it is, and as the client sends it.
        (Secrets(engine_url="https://user:p%40ss-p%40ss@engine.test"), "p@ss-p@ss"),
        (
            Secrets(engine_url="https://user:p%40ss-p%40ss@engine.test"),
            base64.b64encode(b"user:p@ss-p@ss").decode(),
        ),
        # A query's value, encoded as the URL has it and decoded.
        (Secrets(engine_url="https://engine.test?k=ab%2Fcd%2Fef"), "ab%2Fcd%2Fef"),
        (Secrets(engine_url="https://engine.test?k=ab%2Fcd%2Fef"), "ab/cd/ef"),
        (Secrets(engine_url="https://engine.test?k=ab+cd%2Fefgh"), "ab+cd/efgh"),
        # A secret that JSON would write with escapes is still found.
        (Secrets(headers={"X-Api": 'a"b\\c-secret'}), 'a"b\\c-secret'),
    ],
)
def test_the_parts_of_a_secret_are_secrets(
    secrets: Secrets, secret: str, accuracy_run: Run, tmp_path: Path
) -> None:
    accuracy_run["run"]["commands"] = [f"run {secret}"]

    with pytest.raises(SecretFoundError):
        Writer(secrets).write_result(result_of(accuracy_run), tmp_path)

    Writer(secrets).write_log(f"got {secret}.", tmp_path / "log")
    assert (tmp_path / "log").read_text(encoding="utf-8") == "got <redacted>."


def test_no_secret_of_a_run_is_shown_by_the_objects_that_hold_it() -> None:
    assert_holds_nothing_planted(repr(SECRETS))
    assert_holds_nothing_planted(repr(Writer(SECRETS)))


def test_empty_secrets_match_nothing(accuracy_run: Run, tmp_path: Path) -> None:
    secrets = Secrets(engine_url="", headers={"X-Empty": ""})

    Writer(secrets).write_result(result_of(accuracy_run), tmp_path)
    Writer(secrets).write_log("unchanged", tmp_path / "log")

    assert (tmp_path / "log").read_text(encoding="utf-8") == "unchanged"


def test_a_figure_that_is_not_a_number_is_not_written(
    accuracy_run: Run, tmp_path: Path
) -> None:
    result = result_of(accuracy_run)
    result.system.configuration["threshold"] = float("nan")

    with pytest.raises(ValueError, match="JSON"):
        Writer(Secrets()).write_result(result, tmp_path)

    assert written_files(tmp_path) == []


def test_a_secret_that_would_appear_as_a_number_is_refused(
    accuracy_run: Run, tmp_path: Path
) -> None:
    accuracy_run["pages"][0]["metrics"] = {"teds": 987654321}

    with pytest.raises(SecretFoundError):
        Writer(Secrets(headers={"X-Pin": "987654321"})).write_result(
            result_of(accuracy_run), tmp_path
        )

    assert written_files(tmp_path) == []


def test_a_single_label_host_is_not_a_secret_on_its_own(
    accuracy_run: Run, tmp_path: Path
) -> None:
    # A host such as a compose service's name is also the engine's own name.
    secrets = Secrets(engine_url="http://vllm:8000")

    Writer(secrets).write_result(result_of(accuracy_run), tmp_path)
    Writer(secrets).write_log("vllm at http://vllm:8000/v1", tmp_path / "log")

    assert (tmp_path / "log").read_text(encoding="utf-8") == "vllm at <redacted>/v1"


def test_a_short_first_label_of_a_host_is_not_a_secret_on_its_own(
    accuracy_run: Run, tmp_path: Path
) -> None:
    # "engine" and "api" are ordinary words; "engine" is a field of the file.
    secrets = Secrets(engine_url="https://engine.example.test")

    Writer(secrets).write_result(result_of(accuracy_run), tmp_path)
    Writer(secrets).write_log("the engine", tmp_path / "log")

    assert (tmp_path / "log").read_text(encoding="utf-8") == "the engine"


def test_the_pipelines_models_directory_is_not_recorded(
    accuracy_run: Run, tmp_path: Path
) -> None:
    accuracy_run["system"]["configuration"] = {
        "concurrency": 32,
        "models_dir": "/home/john/models",
    }

    path = Writer(Secrets()).write_result(result_of(accuracy_run), tmp_path)

    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["system"]["configuration"] == {"concurrency": 32}


def test_a_url_without_a_scheme_still_gives_its_host(tmp_path: Path) -> None:
    Writer(Secrets(engine_url="engine.example.test:8000")).write_log(
        "resolving engine.example.test", tmp_path / "log"
    )

    assert (tmp_path / "log").read_text(encoding="utf-8") == "resolving <redacted>"


# Made up, as every home directory and machine's name in these tests is.
HOME = "/Users/jane"
HOST_NAME = "Janes-MacBook-Pro.local"


def writer_on_janes_machine() -> Writer:
    return Writer(Secrets(), home=Path(HOME), host_name=HOST_NAME)


def test_the_home_directory_is_written_as_a_tilde(
    accuracy_run: Run, tmp_path: Path
) -> None:
    accuracy_run["run"]["commands"] = [f"run --run-dir {HOME}/.cache/slm-ocr/runs/1"]
    accuracy_run["run"]["diagnostic"] = f"merging off, from {HOME}."
    accuracy_run["benchmark"]["scorer"]["configuration"] = {
        "ground_truth": f"{HOME}/data/truth.json",
        f"{HOME}/data": [HOME, f"file://{HOME.upper()}/x"],
    }
    writer = writer_on_janes_machine()

    path = writer.write_result(result_of(accuracy_run), tmp_path / "results")
    writer.write_log(f"reading {HOME}/data/truth.json\n", tmp_path / "log")

    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["run"]["commands"] == ["run --run-dir ~/.cache/slm-ocr/runs/1"]
    assert written["run"]["diagnostic"] == "merging off, from ~."
    assert written["benchmark"]["scorer"]["configuration"] == {
        "ground_truth": "~/data/truth.json",
        "~/data": ["~", "file://~/x"],
    }
    logged = (tmp_path / "log").read_text(encoding="utf-8")
    assert logged == "reading ~/data/truth.json\n"


def test_a_recorded_command_holds_no_absolute_path_and_is_written(
    accuracy_run: Run, tmp_path: Path
) -> None:
    repository = tmp_path / "repository"
    command = recorded_command(
        [
            "run",
            "--engine",
            str(repository / "local" / ".." / "engine.json"),
            f"--dataset={repository}",
            "--runs",
            # Another home directory's, which the writer refuses in a file.
            "/home/john/.cache/runs",
            "--results",
            "results",
            "--page",
            "tables/a.pdf",
        ],
        repository,
    )

    accuracy_run["run"]["commands"] = [command]
    path = writer_on_janes_machine().write_result(
        result_of(accuracy_run), tmp_path / "results"
    )

    assert json.loads(path.read_text(encoding="utf-8"))["run"]["commands"] == [
        "run --engine engine.json --dataset=. --runs '<elsewhere>/runs' "
        "--results results --page tables/a.pdf"
    ]


@pytest.mark.parametrize(
    ("found", "redacted"),
    [
        ("/Users/john/models/a", "<redacted>/models/a"),
        ("/home/john/models/a", "<redacted>/models/a"),
        ("file:///home/john", "file://<redacted>"),
        # Another user's, whose name begins as this user's does.
        ("/Users/janet/x", "<redacted>/x"),
        ("C:\\Users\\john\\models", "<redacted>\\models"),
        ("C:\\\\Users\\\\john\\\\models", "<redacted>\\\\models"),
        ("d:/users/John Doe/models", "<redacted>/models"),
        ("cd C:\\Users\\john", "cd <redacted>"),
        ("Janes-MacBook-Pro.local", "<redacted>"),
        ("jane@janes-macbook-pro:~$", "jane@<redacted>:~$"),
    ],
)
def test_another_home_directory_or_the_machines_name_is_refused_and_redacted(
    found: str, redacted: str, accuracy_run: Run, tmp_path: Path
) -> None:
    accuracy_run["run"]["commands"] = [found]
    writer = writer_on_janes_machine()

    with pytest.raises(SecretFoundError) as refused:
        writer.write_result(result_of(accuracy_run), tmp_path / "results")
    writer.write_log(found, tmp_path / "log")

    assert written_files(tmp_path) == [tmp_path / "log"]
    assert (tmp_path / "log").read_text(encoding="utf-8") == redacted
    assert "john" not in str(refused.value).casefold()
    assert "macbook" not in str(refused.value).casefold()


def test_a_home_directory_in_a_name_is_refused_without_being_quoted(
    accuracy_run: Run, tmp_path: Path
) -> None:
    accuracy_run["pages"][0]["metrics"] = {"/home/john/x": 1.0}

    with pytest.raises(SecretFoundError) as refused:
        writer_on_janes_machine().write_result(result_of(accuracy_run), tmp_path)

    assert written_files(tmp_path) == []
    assert "john" not in str(refused.value)


@pytest.mark.parametrize("field", ["architecture", "processor", "operating_system"])
def test_the_machines_name_is_refused_as_what_describes_it(
    field: str, accuracy_run: Run, tmp_path: Path
) -> None:
    accuracy_run["client"][field] = HOST_NAME

    with pytest.raises(SecretFoundError):
        writer_on_janes_machine().write_result(result_of(accuracy_run), tmp_path)

    assert written_files(tmp_path) == []


def test_the_writer_reads_the_home_directory_and_name_of_its_own_machine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(Path, "home", lambda: Path(HOME))
    monkeypatch.setattr(platform, "node", lambda: HOST_NAME)

    Writer(Secrets()).write_log(f"{HOME}/x on {HOST_NAME}", tmp_path / "log")

    assert (tmp_path / "log").read_text(encoding="utf-8") == "~/x on <redacted>"


@pytest.mark.parametrize("host_name", ["", "localhost", "Mac", "vm", "10"])
def test_a_machines_name_that_names_no_one_refuses_nothing(
    host_name: str, tmp_path: Path
) -> None:
    text = "localhost, a Mac, vm 10, macOS"

    Writer(Secrets(), home=Path(HOME), host_name=host_name).write_log(
        text, tmp_path / "log"
    )

    assert (tmp_path / "log").read_text(encoding="utf-8") == text


def test_a_home_directory_that_is_the_root_replaces_nothing(tmp_path: Path) -> None:
    Writer(Secrets(), home=Path("/"), host_name="").write_log(
        "/etc/hosts", tmp_path / "log"
    )

    assert (tmp_path / "log").read_text(encoding="utf-8") == "/etc/hosts"


def test_a_write_that_fails_leaves_the_earlier_file_and_nothing_else(
    accuracy_run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = Writer(Secrets())
    path = writer.write_result(result_of(accuracy_run), tmp_path)
    earlier = path.read_bytes()
    accuracy_run["elapsed"]["seconds"] = 6.0

    def fail(self: Path, target: Path) -> Path:
        raise OSError("the disk is full")

    monkeypatch.setattr(Path, "replace", fail)

    with pytest.raises(OSError, match="the disk is full"):
        writer.write_result(result_of(accuracy_run), tmp_path)

    assert path.read_bytes() == earlier
    assert written_files(tmp_path) == [path]


def test_a_local_network_name_is_refused_when_the_host_name_is_an_address(
    accuracy_run: Run, tmp_path: Path
) -> None:
    # A network can name a machine by its address, while the machine still calls
    # itself "<name>.local".
    writer = Writer(Secrets(), home=Path(HOME), host_name="192.0.2.10")
    accuracy_run["run"]["commands"] = ["ping Janes-MacBook-Pro.local."]

    with pytest.raises(SecretFoundError):
        writer.write_result(result_of(accuracy_run), tmp_path / "results")
    writer.write_log(
        "Janes-MacBook-Pro.local. at 192.0.2.10, see ~/.local/share/x.local.yaml",
        tmp_path / "log",
    )

    assert (tmp_path / "log").read_text(encoding="utf-8") == (
        "<redacted>. at <redacted>, see ~/.local/share/x.local.yaml"
    )
