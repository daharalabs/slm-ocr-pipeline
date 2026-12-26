"""A stand-in for an engine's server, run as a process of its own.

It prints the line an engine logs once its weights are loaded, twice, then serves
``/health`` (503 for the first five requests, then 200) until ``/quit``, which
ends it with the status given. Its arguments: the port, the line, the status and
a file it creates when it starts.
"""

import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def main(port: int, loaded_line: str, status: int, started: Path) -> int:
    started.touch()
    print("starting", flush=True)
    time.sleep(0.05)
    # An engine logs on stderr; and a line may come twice, as from two workers.
    for _ in range(2):
        print(loaded_line, file=sys.stderr, flush=True)
        time.sleep(0.05)
    asked: list[str] = []

    class Health(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            ready = self.path == "/quit" or asked.count("/health") > 5
            self.send_response(200 if ready else 503)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

    with HTTPServer(("127.0.0.1", port), Health) as server:
        while "/quit" not in asked:
            server.handle_request()
    print("stopping", flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), sys.argv[2], int(sys.argv[3]), Path(sys.argv[4])))
