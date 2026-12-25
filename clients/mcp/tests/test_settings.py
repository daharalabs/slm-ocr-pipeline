"""What the server reads from its environment, and what stops it at start
(C139, C143): a message that names the variable and repeats no credential."""

import ssl
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from slm_ocr_mcp.settings import SettingsError, load_settings

KEY = "canary-gateway-key"


def environment(tmp_path: Path, **changed: str) -> dict[str, str]:
    """A complete environment for the ``none`` mode, with ``changed``
    variables, named without their prefix; an empty one is left out."""
    variables = {
        "WORKSPACE": str(tmp_path),
        "URL": "http://127.0.0.1:18010",
        "AUTH": "none",
        **changed,
    }
    return {f"SLM_OCR_MCP_{name}": value for name, value in variables.items() if value}


def refused(env: Mapping[str, str]) -> str:
    with pytest.raises(SettingsError) as error:
        load_settings(env)
    message = str(error.value)
    assert "canary" not in message
    return message


def test_the_defaults(tmp_path: Path) -> None:
    settings = load_settings(environment(tmp_path))

    assert settings.url == "http://127.0.0.1:18010"
    assert settings.workspace.root == tmp_path.resolve()
    assert dict(settings.headers) == {}
    assert settings.timeout == 900
    assert settings.max_chars == 100_000
    assert settings.ssl_context is None
    # A proxy of the environment is never sent a request for this machine.
    assert settings.trust_env is False


def test_the_timeout_and_the_cap_can_be_set(tmp_path: Path) -> None:
    settings = load_settings(environment(tmp_path, TIMEOUT="2.5", MAX_CHARS="10"))

    assert settings.timeout == 2.5
    assert settings.max_chars == 10


@pytest.mark.parametrize("missing", ["WORKSPACE", "URL", "AUTH"])
def test_a_required_variable_is_named_when_it_is_missing(
    tmp_path: Path, missing: str
) -> None:
    env = environment(tmp_path, **{missing: ""})

    assert refused(env) == f"SLM_OCR_MCP_{missing} is not set"


@pytest.mark.parametrize("workspace", [".", "documents"])
def test_a_relative_workspace_stops_the_server(tmp_path: Path, workspace: str) -> None:
    assert refused(environment(tmp_path, WORKSPACE=workspace)) == (
        "SLM_OCR_MCP_WORKSPACE is not an absolute path"
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX's permissions")
def test_a_workspace_that_cannot_be_opened_stops_the_server(tmp_path: Path) -> None:
    folder = tmp_path / "closed"
    folder.mkdir(mode=0)
    try:
        message = refused(environment(tmp_path, WORKSPACE=str(folder)))
    finally:
        folder.chmod(0o700)

    assert message == "SLM_OCR_MCP_WORKSPACE cannot be opened: Permission denied"


def test_a_workspace_that_is_no_folder_stops_the_server(tmp_path: Path) -> None:
    assert refused(environment(tmp_path, WORKSPACE=str(tmp_path / "none"))) == (
        "SLM_OCR_MCP_WORKSPACE does not name a directory"
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.com",
        "http://10.0.0.1:8080",
        "http://127.0.0.1.example.com",
        "http://localhost.example.com",
    ],
)
@pytest.mark.parametrize("auth", ["none", "gateway", "modal"])
def test_http_to_another_machine_stops_the_server(
    tmp_path: Path, url: str, auth: str
) -> None:
    credentials = dict.fromkeys(("API_KEY", "MODAL_KEY", "MODAL_SECRET"), KEY)
    env = environment(tmp_path, URL=url, AUTH=auth, **credentials)

    message = refused(env)

    assert message.startswith("SLM_OCR_MCP_URL ")
    assert "https" in message


def test_no_credential_is_only_for_this_machine(tmp_path: Path) -> None:
    message = refused(environment(tmp_path, URL="https://api.example.com"))

    assert message.startswith("SLM_OCR_MCP_AUTH=none ")


@pytest.mark.parametrize(
    "url", ["http://localhost:8080", "http://[::1]:8080/", "http://127.8.9.10"]
)
def test_the_loopback_interface_may_be_reached_over_http(
    tmp_path: Path, url: str
) -> None:
    assert load_settings(environment(tmp_path, URL=url)).url == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "api.example.com",
        "ftp://api.example.com",
        "https://",
        "https://[::1",
        "https://user:canary-password@api.example.com",
        "https://api.example.com/?key=canary-in-a-query",
        "https://api.example.com/#canary",
    ],
)
def test_a_url_that_is_not_a_base_url_stops_the_server(
    tmp_path: Path, url: str
) -> None:
    env = environment(tmp_path, URL=url, AUTH="gateway", API_KEY=KEY)

    assert refused(env).startswith("SLM_OCR_MCP_URL ")


def test_another_authentication_mode_stops_the_server(tmp_path: Path) -> None:
    message = refused(environment(tmp_path, AUTH="canary-basic"))

    assert message == "SLM_OCR_MCP_AUTH must be gateway, modal or none"


def test_the_gateway_mode_sends_the_key_as_a_bearer_token(tmp_path: Path) -> None:
    env = environment(
        tmp_path, URL="https://api.example.com", AUTH="gateway", API_KEY=KEY
    )

    settings = load_settings(env)

    assert dict(settings.headers) == {"Authorization": f"Bearer {KEY}"}
    assert settings.secrets == (KEY,)
    # A proxy that the environment names is used for another machine.
    assert settings.trust_env is True
    assert KEY not in repr(settings)


def test_the_modal_mode_sends_modals_two_headers(tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    # A file may end in a newline.
    secret.write_text("canary-secret\n", encoding="utf-8")
    env = environment(
        tmp_path,
        URL="https://app.modal.run",
        AUTH="modal",
        MODAL_KEY="canary-id",
        MODAL_SECRET_FILE=str(secret),
    )

    settings = load_settings(env)

    assert dict(settings.headers) == {
        "Modal-Key": "canary-id",
        "Modal-Secret": "canary-secret",
    }
    assert set(settings.secrets) == {"canary-id", "canary-secret"}


@pytest.mark.parametrize(
    ("auth", "variables", "message"),
    [
        ("gateway", {}, "SLM_OCR_MCP_API_KEY or SLM_OCR_MCP_API_KEY_FILE must be set"),
        (
            "modal",
            {"MODAL_SECRET": KEY},
            "SLM_OCR_MCP_MODAL_KEY or SLM_OCR_MCP_MODAL_KEY_FILE must be set",
        ),
        (
            "gateway",
            {"API_KEY": KEY, "API_KEY_FILE": "canary"},
            "SLM_OCR_MCP_API_KEY and SLM_OCR_MCP_API_KEY_FILE are both set",
        ),
        (
            "gateway",
            {"API_KEY_FILE": "/canary/none"},
            "SLM_OCR_MCP_API_KEY_FILE cannot be read",
        ),
        (
            "gateway",
            {"API_KEY": "canary with a space"},
            "SLM_OCR_MCP_API_KEY is not one word of printable ASCII",
        ),
        (
            "gateway",
            {"API_KEY": "canary\nwith-a-line"},
            "SLM_OCR_MCP_API_KEY is not one word of printable ASCII",
        ),
        (
            "gateway",
            {"API_KEY": "canary-é"},
            "SLM_OCR_MCP_API_KEY is not one word of printable ASCII",
        ),
    ],
)
def test_a_credential_that_cannot_be_sent_stops_the_server(
    tmp_path: Path, auth: str, variables: dict[str, str], message: str
) -> None:
    env = environment(tmp_path, URL="https://api.example.com", AUTH=auth, **variables)

    assert refused(env) == message


def test_an_empty_key_file_stops_the_server(tmp_path: Path) -> None:
    empty = tmp_path / "key"
    empty.write_bytes(b"\n")
    env = environment(tmp_path, AUTH="gateway", API_KEY_FILE=str(empty))

    assert refused(env) == "SLM_OCR_MCP_API_KEY_FILE is not one word of printable ASCII"


def test_a_key_file_that_is_not_text_stops_the_server(tmp_path: Path) -> None:
    binary = tmp_path / "key"
    binary.write_bytes(b"\xff\xfe")
    env = environment(tmp_path, AUTH="gateway", API_KEY_FILE=str(binary))

    assert refused(env) == "SLM_OCR_MCP_API_KEY_FILE cannot be read"


def test_a_certificate_authority_is_loaded_at_start(tmp_path: Path) -> None:
    system = ssl.get_default_verify_paths().cafile
    authorities = ssl.create_default_context().get_ca_certs(binary_form=True)
    if not authorities:  # pragma: no cover - every CI runner has some
        pytest.skip(f"this system lists no certificate authority ({system})")
    file = tmp_path / "ca.pem"
    file.write_text(ssl.DER_cert_to_PEM_cert(authorities[0]), encoding="ascii")

    settings = load_settings(environment(tmp_path, CA_FILE=str(file)))

    assert settings.ssl_context is not None
    assert len(settings.ssl_context.get_ca_certs()) == 1


@pytest.mark.parametrize("content", [None, "canary, not a certificate"])
def test_a_certificate_file_that_cannot_be_loaded_stops_the_server(
    tmp_path: Path, content: str | None
) -> None:
    file = tmp_path / "ca.pem"
    if content is not None:
        file.write_text(content, encoding="utf-8")

    assert refused(environment(tmp_path, CA_FILE=str(file))) == (
        "SLM_OCR_MCP_CA_FILE does not hold a certificate that can be read"
    )


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "soon"])
def test_a_timeout_that_is_no_time_stops_the_server(tmp_path: Path, value: str) -> None:
    assert refused(environment(tmp_path, TIMEOUT=value)) == (
        "SLM_OCR_MCP_TIMEOUT must be a number of seconds above 0"
    )


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "all"])
def test_a_cap_that_is_no_count_stops_the_server(tmp_path: Path, value: str) -> None:
    assert refused(environment(tmp_path, MAX_CHARS=value)) == (
        "SLM_OCR_MCP_MAX_CHARS must be a whole number above 0"
    )
