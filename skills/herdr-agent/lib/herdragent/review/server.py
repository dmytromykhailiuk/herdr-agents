import hmac
import ipaddress
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import diff, store, tailnet

ASSETS = Path(__file__).resolve().parent / "assets"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_BODY = 2 * 1024 * 1024
MAX_FILE_BYTES = 20 * 1024 * 1024
DEFAULT_IDLE_TIMEOUT = 86400.0
POLL = 0.2
SIDE_CACHE = 16
MIME = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8", ".map": "application/json; charset=utf-8",
    ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".gif": "image/gif",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".woff2": "font/woff2",
    ".woff": "font/woff", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
    "": "text/plain; charset=utf-8",
}
SECURITY_HEADERS = (("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                    ("X-Frame-Options", "DENY"))


def split_host(value):
    value = (value or "").strip().lower()
    if not value:
        return None, None
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            return None, None
        name, rest = value[1:end], value[end + 1:]
        if rest and not rest.startswith(":"):
            return None, None
        port = rest[1:]
    elif value.count(":") == 1:
        name, _, port = value.partition(":")
    elif ":" in value:
        name, port = value, ""
    else:
        name, port = value, ""
    if port:
        if not port.isdigit():
            return None, None
        return name.rstrip("."), int(port)
    return name.rstrip("."), None


def review_process_alive(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False
    try:
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return " review " in f" {cmd} " and " serve" in cmd


class Listener(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    app = None


class App:
    def __init__(self, review, st, token, assets_dir=ASSETS, idle_timeout=DEFAULT_IDLE_TIMEOUT,
                 clock=time.monotonic):
        self.review = review
        self.store = st
        self.token = token
        self.assets_dir = Path(assets_dir)
        self.idle_timeout = idle_timeout
        self.clock = clock
        self.last = clock()
        self.hosts = set(LOCAL_HOSTS)
        self.tls_hosts = set()
        self.listeners = []
        self.threads = []
        self.reason = None
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.files_api = [f.api() for f in review.files]
        self._sides = {}
        if st.line_reader is None:
            st.line_reader = self.side_lines

    def touch(self):
        self.last = self.clock()

    def idle_expired(self):
        return self.idle_timeout > 0 and self.clock() - self.last >= self.idle_timeout

    def bind(self, host, port=0):
        httpd = Listener((host, port), Handler)
        httpd.app = self
        self.listeners.append(httpd)
        return httpd

    def start(self):
        for httpd in self.listeners:
            t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": POLL}, daemon=True,
                                 name=f"review-{httpd.server_address[1]}")
            t.start()
            self.threads.append(t)

    def finish(self, reason):
        with self.lock:
            if self.reason is None:
                self.reason = reason
        self.done.set()

    def wait(self):
        while not self.done.wait(POLL):
            if self.idle_expired():
                self.finish("idle-timeout")
        return self.reason

    def close(self):
        for httpd in self.listeners:
            if self.threads:
                httpd.shutdown()
            httpd.server_close()
        self.threads = []

    def side_lines(self, f, side):
        key = (f.id, side)
        with self.lock:
            if key in self._sides:
                return self._sides[key]
        if side == "new" and f.status != "deleted" and not f.symlink_new:
            full = os.path.join(f.top, f.path)
            if os.path.isfile(full) and os.path.getsize(full) > MAX_FILE_BYTES:
                raise ValueError("file too large")
        try:
            lines = diff.split_lines(diff.side_text(f, side))
        except diff.GitError:
            lines = []
        with self.lock:
            if len(self._sides) >= SIDE_CACHE:
                self._sides.pop(next(iter(self._sides)))
            self._sides[key] = lines
        return lines

    def host_ok(self, value, listen_port):
        name, port = split_host(value)
        if not name or name not in self.hosts:
            return False
        return port is None or port == listen_port or (port == 443 and name in self.tls_hosts)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "herdr-review"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    @property
    def app(self):
        return self.server.app

    def _send(self, code, body=b"", ctype="application/json; charset=utf-8", cache="no-store", headers=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        for k, v in SECURITY_HEADERS + tuple(headers):
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _error(self, code, msg, **extra):
        self._json(code, dict({"error": msg}, **extra))

    def _origin_ok(self):
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        try:
            parts = urlsplit(origin.strip())
            host, port = parts.hostname, parts.port
        except ValueError:
            return False
        if parts.scheme not in ("http", "https") or not host:
            return False
        value = f"[{host}]" if ":" in host else host
        return self.app.host_ok(value if port is None else f"{value}:{port}", self.server.server_address[1])

    def _route(self):
        path = self.path.split("#", 1)[0]
        path, _, query = path.partition("?")
        if not path.startswith(tailnet.PREFIX):
            return None
        tok, sep, sub = path[len(tailnet.PREFIX):].partition("/")
        if not hmac.compare_digest(tok.encode("utf-8"), self.app.token.encode("utf-8")):
            return None
        if not sep:
            return "redirect", query
        return sub, query

    def _dispatch(self, method):
        try:
            if not self.app.host_ok(self.headers.get("Host"), self.server.server_address[1]):
                return self._error(403, "forbidden host")
            route = self._route()
            if route is None:
                return self._error(404, "not found")
            self.app.touch()
            sub, query = route
            if sub == "redirect":
                loc = f"{tailnet.PREFIX}{self.app.token}/" + (f"?{query}" if query else "")
                return self._send(301, b"", "text/plain; charset=utf-8", headers=(("Location", loc),))
            params = {k: v[-1] for k, v in parse_qs(query).items()}
            getters = {"api/review": self.get_review, "api/filediff": self.get_filediff, "api/file": self.get_file}
            writers = {"api/draft": ("PUT", self.put_draft), "api/submit": ("POST", self.post_submit)}
            if method in ("GET", "HEAD"):
                if sub in ("", "index.html"):
                    return self.get_asset("index.html")
                if sub.startswith("assets/"):
                    return self.get_asset(unquote(sub[len("assets/"):]))
                if sub in getters:
                    return getters[sub](params)
                if sub in writers:
                    return self._error(405, "method not allowed")
                return self._error(404, "not found")
            if sub in writers and writers[sub][0] == method:
                if not self._origin_ok():
                    return self._error(403, "forbidden origin")
                return writers[sub][1]()
            if sub in writers or sub in getters:
                return self._error(405, "method not allowed")
            return self._error(404, "not found")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            sys.stderr.write(f"review: {method} {self.path.split('?')[0]} failed\n{traceback.format_exc()}")
            try:
                self._error(500, "internal error")
            except OSError:
                pass

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_POST(self):
        self._dispatch("POST")

    def get_asset(self, name):
        parts = name.split("/")
        if not name or "\0" in name or "\\" in name or any(p in ("", ".", "..") for p in parts):
            return self._error(404, "not found")
        root = os.path.realpath(self.app.assets_dir)
        full = os.path.realpath(os.path.join(root, *parts))
        if not full.startswith(root + os.sep) or not os.path.isfile(full):
            return self._error(404, "not found")
        with open(full, "rb") as f:
            body = f.read()
        ctype = MIME.get(os.path.splitext(full)[1].lower(), "application/octet-stream")
        self._send(200, body, ctype, cache="no-cache")

    def get_review(self, _params):
        self._json(200, self.app.store.payload(self.app.files_api))

    def _file(self, params):
        f = self.app.review.by_id.get(params.get("id") or "")
        if f is None:
            self._error(404, "unknown file id")
        return f

    def get_filediff(self, params):
        f = self._file(params)
        if f is None:
            return
        if f.binary:
            return self._json(200, {"hunks": []})
        if f.untracked and f._hunks is None and os.path.getsize(os.path.join(f.top, f.path)) > MAX_FILE_BYTES:
            return self._error(413, "file too large")
        self._json(200, {"hunks": f.hunks()})

    def get_file(self, params):
        f = self._file(params)
        if f is None:
            return
        side = params.get("side")
        if side not in ("old", "new"):
            return self._error(422, "side must be old or new")
        try:
            start, end = int(params.get("start", "")), int(params.get("end", ""))
        except ValueError:
            return self._error(422, "start and end must be integers")
        if start < 1 or end < start:
            return self._error(422, "need 1 <= start <= end")
        if f.binary:
            return self._error(422, "binary file")
        try:
            lines = self.app.side_lines(f, side)
        except ValueError:
            return self._error(413, "file too large")
        self._json(200, {"lines": lines[start - 1:end], "total": len(lines)})

    def _body(self):
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self.close_connection = True
            self._error(415, "Content-Type must be application/json")
            return None
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            self.close_connection = True
            self._error(411, "Content-Length required")
            return None
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            self._error(413, f"body larger than {MAX_BODY} bytes")
            return None
        raw = self.rfile.read(length)
        try:
            return {"value": json.loads(raw.decode("utf-8"))}
        except (UnicodeDecodeError, ValueError):
            self._error(400, "invalid JSON")
            return None

    def put_draft(self):
        body = self._body()
        if body is None:
            return
        try:
            updated_at = self.app.store.put_draft(body["value"])
        except store.Conflict as e:
            return self._error(409, str(e))
        except store.Invalid as e:
            return self._error(422, "invalid draft", problems=e.problems)
        self._json(200, {"ok": True, "updated_at": updated_at})

    def post_submit(self):
        body = self._body()
        if body is None:
            return
        try:
            out = self.app.store.submit(body["value"])
        except store.Conflict as e:
            return self._error(409, str(e))
        except store.Invalid as e:
            return self._error(422, "; ".join(e.problems), problems=e.problems)
        self.close_connection = True
        self._json(200, {"ok": True, "result_file": out})
        self.app.finish("submitted")


def emit(line):
    try:
        print(line, flush=True)
    except (BrokenPipeError, OSError):
        pass


def _install_signals(holder, server_path):
    def handler(signum, _frame):
        rec = store.read_json(server_path)
        stop = isinstance(rec, dict) and rec.get("stop_requested") and rec.get("pid") == os.getpid()
        reason = "stop" if stop else "signal"
        if holder.get("app") is not None:
            holder["app"].finish(reason)
        else:
            holder.setdefault("reason", reason)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):
            pass


def _is_ip(value):
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _mark_exited(server_path, info, reason):
    rec = dict(info, exited=reason, ended_at=store.now_iso())
    rec.pop("stop_requested", None)
    try:
        store.write_json(server_path, rec, store.DRAFT_MODE)
    except OSError:
        pass


def run(repos, out, base=None, title=None, expose="auto", port=0, no_open=False,
        idle_timeout=DEFAULT_IDLE_TIMEOUT, env=None, assets_dir=ASSETS):
    _, server_path = store.side_paths(out)
    prev = store.read_json(server_path)
    if (isinstance(prev, dict) and not prev.get("exited") and prev.get("pid") != os.getpid()
            and review_process_alive(prev.get("pid"))):
        emit(f"review: error another review server (pid {prev.get('pid')}) is running for {out}")
        return 2
    if isinstance(prev, dict) and not prev.get("exited") and prev.get("tailscale_path"):
        tailnet.remove_mapping(prev["tailscale_path"], env)
    base_info = {"pid": os.getpid(), "out": out, "started_at": store.now_iso()}
    holder = {}
    _install_signals(holder, server_path)
    try:
        review = diff.collect(repos, base)
    except diff.GitError as e:
        _mark_exited(server_path, base_info, "git-error")
        emit(f"review: git error: {e}")
        return 3
    if not review.files:
        _mark_exited(server_path, base_info, "empty-diff")
        emit("review: empty diff")
        return 3
    title = title or "Review: " + ", ".join(r["name"] for r in review.repos)
    st = store.Store(out, review, title)
    token = secrets.token_urlsafe(16)
    app = App(review, st, token, assets_dir=assets_dir, idle_timeout=idle_timeout)
    dropped = st.restore()
    try:
        primary = app.bind("127.0.0.1", port)
    except OSError as e:
        _mark_exited(server_path, base_info, "listen-error")
        emit(f"review: error cannot listen on 127.0.0.1:{port}: {e}")
        return 1
    local_port = primary.server_address[1]
    holder["app"] = app
    if holder.get("reason"):
        app.finish(holder["reason"])

    def bind_extra(ip):
        try:
            return app.bind(ip, local_port).server_address[1]
        except OSError:
            return app.bind(ip, 0).server_address[1]

    exposure = tailnet.expose(expose, local_port, token, bind_extra, env=env)
    app.hosts |= exposure.hosts
    app.tls_hosts |= {h for h in exposure.hosts if not _is_ip(h)} if exposure.mode == "tailscale-serve" else set()
    path = tailnet.mount_path(token)
    local_url = f"http://127.0.0.1:{local_port}{path}/"
    urls = [local_url] + exposure.urls
    warnings = list(exposure.warnings)
    if dropped:
        warnings.append(f"dropped {dropped} draft comment(s) on files that are no longer in the diff")
    info = dict(base_info, port=local_port, token=token, urls=urls, warnings=warnings, expose=exposure.mode,
                tailscale_path=exposure.tailscale_path)
    app.start()
    store.write_json(server_path, info, store.DRAFT_MODE)
    emit("review: ready")
    for u in urls:
        emit(f"url: {u}")
    for w in warnings:
        emit(f"warning: {w}")
    if not no_open and not app.done.is_set():
        try:
            webbrowser.open(local_url)
        except Exception:
            pass
    try:
        reason = app.wait()
    finally:
        app.close()
        ok, msg = exposure.teardown()
        if not ok:
            emit(f"warning: could not remove the tailscale mapping ({msg}); run: "
                 f"tailscale serve --https=443 --set-path {exposure.tailscale_path} off")
        info["tailscale_path"] = exposure.tailscale_path
    _mark_exited(server_path, info, reason)
    if reason == "submitted":
        emit(f"review: submitted {out}")
        return 0
    emit(f"review: stopped {reason}")
    return 4
