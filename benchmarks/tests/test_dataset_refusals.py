"""What the fetch refuses before it trusts a server or a manifest."""

import subprocess
from pathlib import Path

import httpx
import pytest

from hub_support import REPOSITORY, REVISION, manifest_of, serve
from slm_ocr_bench import datasets
from slm_ocr_bench.datasets import (
    DatasetFile,
    DownloadError,
    Manifest,
    ManifestError,
    fetch,
    hub_client,
    load_manifest,
)

FILES = {"README.md": b"a made-up dataset\n"}
_FILE = DatasetFile("README.md", 1, "1" * 64)


@pytest.mark.parametrize(
    "revision",
    ["", "main", "v1.6", "refs/heads/main", REVISION[:12], REVISION.upper()],
)
def test_a_url_that_names_no_commit_is_refused(revision: str) -> None:
    # A file's URL is made from its manifest, which cannot name anything else.
    with pytest.raises(ManifestError, match="commit"):
        Manifest(REPOSITORY, revision, (_FILE,))


@pytest.mark.parametrize(
    "path",
    [
        "../outside",
        "images/../../outside",
        "/etc/outside",
        "images//one.png",
        "./one.png",
        "images\\one.png",
        # On Windows a drive, which would leave the cache, or a file's stream.
        "C:/outside",
        "images/C:outside",
        "",
    ],
)
def test_a_path_that_could_leave_the_cache_is_refused(path: str) -> None:
    with pytest.raises(ManifestError, match="path"):
        Manifest(REPOSITORY, REVISION, (DatasetFile(path, 1, "1" * 64),))


@pytest.mark.parametrize(
    ("repository", "files", "said"),
    [
        ("dataset", (_FILE,), "repository"),
        ("../../example", (_FILE,), "repository"),
        (REPOSITORY, (DatasetFile("a", -1, "1" * 64),), "size"),
        (REPOSITORY, (DatasetFile("a", 1, "1" * 40),), "SHA-256"),
        (REPOSITORY, (_FILE, _FILE), "twice"),
    ],
)
def test_a_manifest_that_does_not_say_what_a_file_is_is_refused(
    repository: str, files: tuple[DatasetFile, ...], said: str
) -> None:
    with pytest.raises(ManifestError, match=said):
        Manifest(repository, REVISION, files)


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """A certificate for 127.0.0.1 that no authority signed, and its key."""
    directory = tmp_path_factory.mktemp("tls")
    certificate, key = directory / "certificate.pem", directory / "key.pem"
    subprocess.run(  # noqa: S603 - fixed arguments, no shell
        [  # noqa: S607 - whichever openssl is installed
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(certificate),
        ],
        check=True,
        capture_output=True,
    )
    return certificate, key


def test_a_server_whose_certificate_fails_verification_is_refused(
    tmp_path: Path, certificate: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)

    with serve(FILES, certificate=certificate) as hub:
        with pytest.raises(DownloadError, match="CERTIFICATE_VERIFY_FAILED"):
            fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)
        assert hub.requests == []
        assert list(tmp_path.iterdir()) == []

        # The control: once the certificate is trusted, the same server serves.
        monkeypatch.setenv("SSL_CERT_FILE", str(certificate[0]))
        fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)

    assert (tmp_path / "README.md").read_bytes() == FILES["README.md"]


def test_plain_http_is_refused_off_this_machine(tmp_path: Path) -> None:
    with pytest.raises(DownloadError, match="HTTPS"):
        fetch(manifest_of(FILES), tmp_path, endpoint="http://hub.example.test")


def test_a_redirect_to_plain_http_elsewhere_is_refused(tmp_path: Path) -> None:
    with serve(FILES) as hub:
        hub.redirects = {"README.md": "http://hub.example.test/README.md"}
        with pytest.raises(DownloadError, match="HTTPS"):
            fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)

    assert list(tmp_path.iterdir()) == []


def test_an_https_endpoint_cannot_be_downgraded_to_plain_http(
    tmp_path: Path, certificate: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate[0]))
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)

    # The plain server is on this machine, where a stand-in may be asked over
    # plain HTTP: but not on the word of an HTTPS endpoint.
    with serve(FILES) as plain, serve(FILES, certificate=certificate) as hub:
        hub.redirects = {
            "README.md": f"{plain.url}/datasets/{REPOSITORY}"
            f"/resolve/{REVISION}/README.md"
        }
        with pytest.raises(DownloadError, match="HTTPS"):
            fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)

    assert plain.requests == []
    assert list(tmp_path.iterdir()) == []


def test_a_redirect_to_another_host_is_refused(tmp_path: Path) -> None:
    with serve(FILES) as hub:
        hub.redirects = {"README.md": "https://elsewhere.example.test/README.md"}
        with pytest.raises(DownloadError, match="not a host of the Hub"):
            fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)

    assert list(tmp_path.iterdir()) == []


def _redirected(endpoint: str, location: str) -> list[str]:
    """The URLs asked for when ``endpoint`` answers ``location``. Nothing is
    sent anywhere: the answers are made here."""
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if len(asked) == 1:
            return httpx.Response(302, headers={"Location": location})
        return httpx.Response(200)

    with hub_client(endpoint, transport=httpx.MockTransport(answer)) as client:
        client.get(f"{endpoint}/a")
    return asked


@pytest.mark.parametrize(
    ("endpoint", "location", "followed"),
    [
        (
            "https://huggingface.co",
            "https://us.aws.cdn.hf.co/x",
            "https://us.aws.cdn.hf.co/x",
        ),
        (
            "https://huggingface.co",
            "https://cdn-lfs.hf.co/x",
            "https://cdn-lfs.hf.co/x",
        ),
        ("https://huggingface.co", "/x", "https://huggingface.co/x"),
        ("https://mirror.example.test", "/x", "https://mirror.example.test/x"),
        (
            "https://mirror.example.test",
            "https://huggingface.co/x",
            "https://huggingface.co/x",
        ),
    ],
)
def test_a_redirect_to_a_host_of_the_hub_or_the_same_host_is_followed(
    endpoint: str, location: str, followed: str
) -> None:
    assert _redirected(endpoint, location) == [f"{endpoint}/a", followed]


@pytest.mark.parametrize(
    "location",
    [
        "https://nothf.co/x",
        "https://hf.co.example.test/x",
        "https://huggingface.co.example.test/x",
        "https://cdn.huggingface.co.example.test/x",
    ],
)
def test_a_host_that_only_looks_like_the_hub_s_is_refused(location: str) -> None:
    with pytest.raises(DownloadError, match="not a host of the Hub"):
        _redirected("https://huggingface.co", location)


def test_a_redirect_to_the_hub_s_hosts_over_plain_http_is_refused() -> None:
    with pytest.raises(DownloadError, match="HTTPS"):
        _redirected("https://huggingface.co", "http://us.aws.cdn.hf.co/x")


def test_a_redirect_as_the_hub_makes_one_is_followed(tmp_path: Path) -> None:
    with serve(FILES | {"elsewhere": FILES["README.md"]}) as hub:
        hub.redirects = {
            "README.md": f"/datasets/{REPOSITORY}/resolve/{REVISION}/elsewhere"
        }
        fetch(manifest_of(FILES), tmp_path, endpoint=hub.url)

    assert (tmp_path / "README.md").read_bytes() == FILES["README.md"]


@pytest.mark.parametrize(
    ("written", "said"),
    [
        (None, "cannot read the manifest"),
        ('{"files": []}', "cannot read the manifest"),
        (
            Manifest(REPOSITORY, REVISION, (_FILE,)).to_json(),
            "which is pinned",
        ),
    ],
)
def test_a_committed_manifest_that_is_not_the_pinned_datasets_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    written: str | None,
    said: str,
) -> None:
    monkeypatch.setattr(datasets, "MANIFESTS", tmp_path)
    if written is not None:
        (tmp_path / "olmocrbench.json").write_text(written)

    with pytest.raises(ManifestError, match=said):
        load_manifest("olmocrbench")
