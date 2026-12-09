"""Entry point HTTP server for iMagnum 90+ AR Control Tower."""

from __future__ import annotations

import argparse
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from backend.api import handle_api_request
from backend.db import get_conn, init_schema, seed_database

STATIC_DIR = Path(__file__).resolve().parent / "static"


class ControlTowerHandler(BaseHTTPRequestHandler):
    server_version = "iMagnumControlTower/1.0"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        # Quiet clean request log
        pass

    def _handle_api(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(length) if length > 0 else b""
        hdrs = {k: v for k, v in self.headers.items()}
        try:
            status, content_type, payload, extra = handle_api_request(method, self.path, hdrs, body)
        except Exception as exc:
            status = 500
            content_type = "application/json; charset=utf-8"
            payload = f'{{"error": "{str(exc).replace(chr(34), chr(39))}"}}'.encode("utf-8")
            extra = {}

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(payload)

    def _serve_static(self, req_path: str) -> None:
        clean = urlparse(req_path).path
        if clean in ("", "/"):
            clean = "/index.html"
        target = (STATIC_DIR / clean.lstrip("/")).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            target = STATIC_DIR / "index.html"

        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8" if ctype.startswith("text/") or ctype == "application/javascript" else ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/api/"):
            self._handle_api("GET")
        else:
            self._serve_static(self.path)

    def do_POST(self) -> None:  # noqa: N802
        if self.path.startswith("/api/"):
            self._handle_api("POST")
        else:
            self.send_error(404)

    def do_PATCH(self) -> None:  # noqa: N802
        if self.path.startswith("/api/"):
            self._handle_api("PATCH")
        else:
            self.send_error(404)

    def do_DELETE(self) -> None:  # noqa: N802
        if self.path.startswith("/api/"):
            self._handle_api("DELETE")
        else:
            self.send_error(404)


def bootstrap_db() -> None:
    with get_conn() as conn:
        init_schema(conn)
        seed_database(conn)


def main() -> None:
    env_port = os.environ.get("PORT")
    default_host = os.environ.get("HOST", "0.0.0.0" if env_port else "127.0.0.1")
    default_port = int(env_port) if env_port else 8050

    parser = argparse.ArgumentParser(description="Run iMagnum 90+ AR Control Tower")
    parser.add_argument("--host", default=default_host)
    parser.add_argument("--port", type=int, default=default_port)
    args = parser.parse_args()

    bootstrap_db()
    server = ThreadingHTTPServer((args.host, args.port), ControlTowerHandler)
    print(f"iMagnum 90+ AR Control Tower running at http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
