"""Lightweight localhost HTTP range proxy for smooth WebView2 <video> playback & seeking."""

from __future__ import annotations

import hashlib
import secrets
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from backend.ig_session import resolve_cookie_options


class ReelStreamProxy:
    """Resolve and proxy progressive MP4 reel streams with HTTP Range support."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._token = secrets.token_urlsafe(16)
        self._cache: dict[str, dict[str, Any]] = {}
        self._server: ThreadingHTTPServer | None = None
        self._port: int = 0

    def _ensure_server(self) -> int:
        with self._lock:
            if self._server is not None:
                return self._port
            proxy_ref = self

            class _Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                    return

                def do_HEAD(self) -> None:  # noqa: N802
                    self._handle(head_only=True)

                def do_GET(self) -> None:  # noqa: N802
                    self._handle(head_only=False)

                def _handle(self, head_only: bool = False) -> None:
                    parsed = urllib.parse.urlparse(self.path)
                    qs = urllib.parse.parse_qs(parsed.query)
                    if (qs.get("token") or [""])[0] != proxy_ref._token:
                        self.send_error(403, "Forbidden")
                        return
                    stream_id = parsed.path.rsplit("/", 1)[-1]
                    entry = proxy_ref._get_entry(stream_id)
                    if not entry:
                        self.send_error(404, "Stream expired")
                        return

                    target_url = str(entry.get("url") or "").strip()
                    parsed_target = urllib.parse.urlparse(target_url)
                    if parsed_target.scheme not in ("http", "https"):
                        self.send_error(403, "Forbidden stream scheme")
                        return

                    req_headers = dict(entry.get("headers") or {})
                    if self.headers.get("Range"):
                        req_headers["Range"] = self.headers["Range"]
                    req_headers.setdefault("Accept-Encoding", "identity")

                    req = urllib.request.Request(target_url, headers=req_headers, method="GET")
                    try:
                        with urllib.request.urlopen(req, timeout=20) as upstream:
                            status = getattr(upstream, "status", 200) or 200
                            self.send_response(status)
                            ctype = upstream.headers.get("Content-Type") or "video/mp4"
                            self.send_header("Content-Type", ctype)
                            self.send_header("Accept-Ranges", upstream.headers.get("Accept-Ranges") or "bytes")
                            req_origin = str(self.headers.get("Origin") or "").strip()
                            if req_origin.startswith("http://127.0.0.1:") or req_origin.startswith("http://localhost:"):
                                self.send_header("Access-Control-Allow-Origin", req_origin)
                            else:
                                self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1")
                            for h in ("Content-Length", "Content-Range"):
                                val = upstream.headers.get(h)
                                if val:
                                    self.send_header(h, val)
                            self.end_headers()
                            if head_only:
                                return
                            while True:
                                chunk = upstream.read(65536)
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                        return
                    except urllib.error.HTTPError as http_exc:
                        try:
                            self.send_error(http_exc.code, http_exc.reason or "Upstream HTTP error")
                        except Exception:
                            pass
                    except Exception:
                        try:
                            self.send_error(502, "Upstream stream error")
                        except Exception:
                            pass

            class _QuietThreadingHTTPServer(ThreadingHTTPServer):
                def handle_error(self, request: Any, client_address: Any) -> None:
                    _, exc, _ = sys.exc_info()
                    if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
                        return
                    super().handle_error(request, client_address)

            server = _QuietThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            server.daemon_threads = True
            self._server = server
            self._port = int(server.server_address[1])
            threading.Thread(target=server.serve_forever, daemon=True, name="reel-stream-proxy").start()
            return self._port

    def _get_entry(self, stream_id: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._cache.get(stream_id)
            if not entry:
                return None
            if time.time() > entry.get("expires_at", 0):
                self._cache.pop(stream_id, None)
                return None
            return entry

    def get_stream_url(
        self,
        reel_url: str,
        *,
        cookies_browser: str = "none",
        cookies_file: str = "",
        fb_cookies_file: str = "",
    ) -> dict[str, Any]:
        """Resolve a progressive MP4 stream for in-app playback via local Range proxy."""
        clean_url = (reel_url or "").strip()
        if not clean_url:
            return {"ok": False, "error": "Missing reel URL."}

        stream_id = hashlib.sha1(clean_url.encode("utf-8")).hexdigest()[:16]
        port = self._ensure_server()
        cached = self._get_entry(stream_id)
        if cached:
            return {
                "ok": True,
                "stream_url": f"http://127.0.0.1:{port}/stream/{stream_id}?token={self._token}",
                "cached": True,
            }

        try:
            import yt_dlp  # type: ignore
        except ImportError:
            return {"ok": False, "error": "yt-dlp is not installed."}

        cookie_opts, _ = resolve_cookie_options(
            clean_url,
            cookies_browser=cookies_browser,
            cookies_file=cookies_file,
            fb_cookies_file=fb_cookies_file,
        )
        opts: dict[str, Any] = {
            "skip_download": True,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "socket_timeout": 20,
            "format": "best[ext=mp4][vcodec!=none][acodec!=none]/best[vcodec!=none][acodec!=none]/best",
        }
        opts.update(cookie_opts)

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(clean_url, download=False) or {}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        direct_url = str(info.get("url") or "").strip()
        headers = dict(info.get("http_headers") or {})
        if not direct_url:
            fmts = [
                f for f in (info.get("formats") or [])
                if isinstance(f, dict) and f.get("url") and f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none")
            ]
            if fmts:
                best = max(fmts, key=lambda f: (int(f.get("height") or 0), float(f.get("tbr") or 0)))
                direct_url = str(best.get("url") or "").strip()
                headers.update(best.get("http_headers") or {})

        if not direct_url:
            return {"ok": False, "error": "No playable MP4 stream found for this reel."}

        now = time.time()
        with self._lock:
            expired = [k for k, v in self._cache.items() if v.get("expires_at", 0) <= now]
            for k in expired:
                self._cache.pop(k, None)
            while len(self._cache) >= 40:
                self._cache.pop(next(iter(self._cache)), None)
            self._cache[stream_id] = {
                "url": direct_url,
                "headers": headers,
                "expires_at": now + 1500,
            }

        return {
            "ok": True,
            "stream_url": f"http://127.0.0.1:{port}/stream/{stream_id}?token={self._token}",
            "cached": False,
        }

    def stop(self) -> None:
        with self._lock:
            srv = self._server
            self._server = None
        if srv is not None:
            def _shutdown() -> None:
                try:
                    srv.shutdown()
                except Exception:
                    pass
                try:
                    srv.server_close()
                except Exception:
                    pass

            threading.Thread(target=_shutdown, daemon=True, name="reel-stream-stop").start()
