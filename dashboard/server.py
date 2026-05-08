"""dashboard/server.py — stdlib http.server for homeops dashboard.

GET /              -> rendered HTML from render.render_html()
GET /file?path=... -> serves a draft/digest file (read-only, paths validated
                       to stay inside ROOT)
GET /healthz       -> "ok"

Run: python3 -m dashboard.server
or:  python3 dashboard/server.py
"""
from __future__ import annotations

import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
from dashboard import render  # noqa: E402


def _safe_relative(path: str) -> Path | None:
    """Block path-traversal. The path must resolve inside ROOT and exist."""
    try:
        p = (ROOT / path).resolve()
    except Exception:
        return None
    try:
        p.relative_to(ROOT.resolve())
    except ValueError:
        return None
    if not p.exists() or not p.is_file():
        return None
    # only allow under digests/ drafts/ decisions/ logs/ memory/
    parts = p.relative_to(ROOT.resolve()).parts
    if not parts or parts[0] not in ("digests", "drafts", "decisions",
                                      "logs", "memory"):
        return None
    return p


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # quiet
        return

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path in ("/", "/index.html"):
            try:
                html = render.render_html()
            except Exception as ex:
                err = (f"<pre style='font-family:monospace;color:#e25c5c;"
                       f"padding:18px'>render failed: {type(ex).__name__}: "
                       f"{ex}</pre>")
                self._send(500, err.encode("utf-8"), "text/html; charset=utf-8")
                return
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if u.path == "/healthz":
            self._send(200, b"ok\n", "text/plain")
            return
        if u.path == "/file":
            qs = urllib.parse.parse_qs(u.query)
            path = (qs.get("path") or [""])[0]
            target = _safe_relative(path) if path else None
            if not target:
                self._send(404, b"not found\n", "text/plain")
                return
            ctype = ("text/markdown; charset=utf-8"
                     if target.suffix in (".md", ".txt")
                     else ("text/csv; charset=utf-8"
                           if target.suffix == ".csv"
                           else "text/plain; charset=utf-8"))
            self._send(200, target.read_bytes(), ctype)
            return
        self._send(404, b"not found\n", "text/plain")


def serve() -> None:
    cfg = cfg_mod.get().get("dashboard", {})
    port = int(cfg.get("port", 8742))
    bind = cfg.get("bind", "127.0.0.1")
    print(f"[dashboard] http://{bind}:{port}", flush=True)
    srv = ThreadingHTTPServer((bind, port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.server_close()


if __name__ == "__main__":
    serve()
