"""A stand-in for the Hugging Face Hub, on this machine, serving files the tests
make up.

It answers the requests the harness makes: a file at
``/datasets/<repository>/resolve/<revision>/<path>``, or without ``datasets``
for a model's, and the listing of a revision at
``/api/datasets/<repository>/tree/<revision>``.
"""

import hashlib
import json
import ssl
import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from slm_ocr_bench.datasets import DatasetFile, Manifest

REPOSITORY = "example/dataset"
REVISION = "0123456789abcdef0123456789abcdef01234567"


def manifest_of(files: dict[str, bytes]) -> Manifest:
    """The manifest that describes ``files`` as they are."""
    return Manifest(
        repository=REPOSITORY,
        revision=REVISION,
        files=tuple(
            DatasetFile(path, len(data), hashlib.sha256(data).hexdigest())
            for path, data in files.items()
        ),
    )


@dataclass
class Hub:
    """What the stand-in serves, and what it was asked for."""

    files: dict[str, bytes]
    url: str = ""
    requests: list[str] = field(default_factory=list[str])
    """The path of each request, decoded."""
    cut_off: set[str] = field(default_factory=set[str])
    """Files whose transfer breaks off halfway."""
    redirects: dict[str, str] = field(default_factory=dict[str, str])
    """Files answered with a redirect, and where to."""
    lfs: set[str] = field(default_factory=set[str])
    """Files the listing reports as stored in Git LFS."""
    page_size: int = 1000
    """The entries in one page of the listing."""
    served: dict[str, bytes] = field(default_factory=dict[str, bytes])
    """Files served otherwise than the listing says."""

    def downloads(self) -> list[str]:
        """The files that were asked for, by their path in the dataset."""
        marker = f"/resolve/{REVISION}/"
        return [r.split(marker, 1)[1] for r in self.requests if marker in r]


def _git_blob(data: bytes) -> str:
    """The object ID Git gives a file, which the listing reports."""
    blob = b"blob %d\0" % len(data) + data
    return hashlib.sha1(blob, usedforsecurity=False).hexdigest()


def _handler(hub: Hub) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = unquote(urlsplit(self.path).path)
            hub.requests.append(path)
            if path == f"/api/datasets/{REPOSITORY}/tree/{REVISION}":
                self._list(parse_qs(urlsplit(self.path).query))
                return
            marker = f"/datasets/{REPOSITORY}/resolve/{REVISION}/"
            if path.startswith(model := f"/{REPOSITORY}/resolve/{REVISION}/"):
                marker = model
            name = path.removeprefix(marker)
            if name in hub.redirects:
                self.send_response(302)
                self.send_header("Location", hub.redirects[name])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            data = hub.served.get(name, hub.files.get(name))
            if not path.startswith(marker) or data is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if name in hub.cut_off:
                self.wfile.write(data[: len(data) // 2])
                self.close_connection = True
                return
            self.wfile.write(data)

        def _list(self, query: dict[str, list[str]]) -> None:
            # As the Hub does: directories among the files, a page at a time,
            # and the next page's URL in the Link header.
            entries: list[dict[str, object]] = [
                {"type": "directory", "path": "images", "size": 0, "oid": "0" * 40}
            ]
            for name, data in hub.files.items():
                entry: dict[str, object] = {
                    "type": "file",
                    "path": name,
                    "size": len(data),
                    "oid": _git_blob(data),
                }
                if name in hub.lfs:
                    sha256 = hashlib.sha256(data).hexdigest()
                    entry["lfs"] = {"oid": sha256, "size": len(data)}
                    entry["oid"] = "f" * 40
                entries.append(entry)
            start = int(query.get("cursor", ["0"])[0])
            body = json.dumps(entries[start : start + hub.page_size]).encode()
            self.send_response(200)
            if start + hub.page_size < len(entries):
                following = (
                    f"{hub.url}/api/datasets/{REPOSITORY}/tree/{REVISION}"
                    f"?recursive=true&cursor={start + hub.page_size}"
                )
                self.send_header("Link", f'<{following}>; rel="next"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

    return Handler


@contextmanager
def serve(
    files: dict[str, bytes], *, certificate: tuple[Path, Path] | None = None
) -> Generator[Hub]:
    """The stand-in, serving ``files`` until the block ends. With
    ``certificate``, a certificate and its key, it serves over HTTPS."""
    hub = Hub(files=dict(files))
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(hub))
    scheme = "http"
    if certificate is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*certificate)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        scheme = "https"
    hub.url = f"{scheme}://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield hub
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
