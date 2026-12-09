"""WSGI entry point for PythonAnywhere and standard WSGI servers."""

from __future__ import annotations

import mimetypes
import threading
from http import HTTPStatus
from pathlib import Path
from typing import Callable, Iterable, List, Tuple

from backend.api import handle_api_request
from backend.db import get_conn, init_schema, seed_database

STATIC_DIR = Path(__file__).resolve().parent / "static"
_BOOTSTRAPPED = False
_BOOT_LOCK = threading.Lock()


def _ensure_db() -> None:
    global _BOOTSTRAPPED
    if _BOOTSTRAPPED:
        return
    with _BOOT_LOCK:
        if not _BOOTSTRAPPED:
            with get_conn() as conn:
                init_schema(conn)
                seed_database(conn)
            _BOOTSTRAPPED = True


def _status_line(code: int) -> str:
    try:
        phrase = HTTPStatus(code).phrase
    except ValueError:
        phrase = "OK"
    return f"{code} {phrase}"


def application(
    environ: dict,
    start_response: Callable[[str, List[Tuple[str, str]]], None],
) -> Iterable[bytes]:
    """PEP 3333 WSGI application serving static assets and /api/* endpoints."""
    _ensure_db()

    method = environ.get("REQUEST_METHOD", "GET").upper()
    path = environ.get("PATH_INFO", "/") or "/"
    query = environ.get("QUERY_STRING", "")
    full_path = f"{path}?{query}" if query else path

    if path.startswith("/api/"):
        try:
            content_length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            content_length = 0
        body = environ["wsgi.input"].read(content_length) if content_length > 0 else b""
        headers = {}
        for k, v in environ.items():
            if k.startswith("HTTP_"):
                hdr_name = k[5:].replace("_", "-").title()
                headers[hdr_name] = v

        status, content_type, payload, extra = handle_api_request(method, full_path, headers, body)
        resp_headers = [
            ("Content-Type", content_type),
            ("Content-Length", str(len(payload))),
            ("Cache-Control", "no-store"),
        ]
        for k, v in extra.items():
            resp_headers.append((k, v))
        start_response(_status_line(status), resp_headers)
        return [payload]

    clean = "/index.html" if path in ("", "/") else path
    target = (STATIC_DIR / clean.lstrip("/")).resolve()
    if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
        target = STATIC_DIR / "index.html"

    ctype, _ = mimetypes.guess_type(str(target))
    if not ctype:
        ctype = "application/octet-stream"
    if ctype.startswith("text/") or ctype == "application/javascript":
        ctype = f"{ctype}; charset=utf-8"

    data = target.read_bytes()
    start_response(
        "200 OK",
        [("Content-Type", ctype), ("Content-Length", str(len(data))), ("Cache-Control", "no-store")],
    )
    return [data]
