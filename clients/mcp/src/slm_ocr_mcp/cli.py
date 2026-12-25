"""``slm-ocr-mcp``: the server over stdio, and no other transport.

Standard output carries the protocol alone; logs go to standard error.
"""

import logging
import os
import sys
from collections.abc import Sequence

from slm_ocr_mcp.redaction import RedactingFormatter
from slm_ocr_mcp.server import build_server
from slm_ocr_mcp.settings import SettingsError, load_settings


def _configure_logging(secrets: Sequence[str]) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(RedactingFormatter(secrets))
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    logging.getLogger("slm_ocr_mcp").setLevel(logging.INFO)


def main() -> None:
    try:
        settings = load_settings(os.environ)
    except SettingsError as error:
        print(f"slm-ocr-mcp: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    _configure_logging(settings.secrets)
    build_server(settings).run("stdio")
