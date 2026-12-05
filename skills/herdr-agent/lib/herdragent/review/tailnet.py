import json
import os
import shutil
import socket
import subprocess
import time
from urllib.parse import urlsplit

ENV_BIN = "HERDR_REVIEW_TAILSCALE"
APP_BIN = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
PREFIX = "/herdr-review/"
EXPOSE_MODES = ("auto", "tailscale-serve", "tailnet-ip", "off")
NOT_AVAILABLE = "tailscale not available; page is reachable on this Mac only"
NO_TAILNET_IP = "tailnet IP not available; page is reachable on this Mac only"
BUSY = "Another client is changing the serve config"
NO_HANDLER = "handler does not exist"
ATTEMPTS = 3
RETRY_DELAY = 0.5
CMD_TIMEOUT = 10


def _executable(path):
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def find_binary(env=None):
    env = os.environ if env is None else env
    if ENV_BIN in env:
        value = env[ENV_BIN].strip()
        if not value:
            return None
        path = os.path.expanduser(value)
        if os.sep not in path:
            path = shutil.which(path, path=env.get("PATH")) or ""
        return path if _executable(path) else None
    found = shutil.which("tailscale", path=env.get("PATH"))
    if found:
        return found
    return APP_BIN if _executable(APP_BIN) else None


def mount_path(token):
    return f"{PREFIX}{token}"


def port_listening(port, host="127.0.0.1", timeout=0.3):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def proxy_port(proxy):
    try:
        parts = urlsplit(proxy if "://" in proxy else "http://" + proxy)
        if parts.hostname not in ("127.0.0.1", "localhost", "::1"):
            return None
        return parts.port
    except (ValueError, TypeError):
        return None


class Tailscale:
    def __init__(self, binary, env=None, timeout=CMD_TIMEOUT, sleep=time.sleep):
        self.binary = binary
        self.env = dict(os.environ if env is None else env)
        self.timeout = timeout
        self.sleep = sleep

    def run(self, *args):
        try:
            proc = subprocess.run([self.binary, *args], env=self.env, capture_output=True, text=True,
                                  timeout=self.timeout, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as e:
            return -1, "", str(e)
        return proc.returncode, proc.stdout, proc.stderr

    def _json(self, *args):
        rc, out, _ = self.run(*args)
        if rc != 0:
            return None
        try:
            data = json.loads(out or "{}")
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def status(self):
        return self._json("status", "--json")

    def running(self):
        st = self.status()
        return bool(st) and st.get("BackendState") == "Running"

    def dns_name(self, status=None):
        st = status if status is not None else self.status()
        name = ((st or {}).get("Self") or {}).get("DNSName") or ""
        return name.rstrip(".").lower() or None

    def ip4(self):
        rc, out, _ = self.run("ip", "-4")
        if rc != 0:
            return None
        for line in out.splitlines():
            line = line.strip()
            if line:
                return line
        return None

    def handlers(self):
        cfg = self._json("serve", "status", "--json") or {}
        out = []
        web = cfg.get("Web") or {}
        if not isinstance(web, dict):
            return out
        for hostport, entry in web.items():
            for path, handler in ((entry or {}).get("Handlers") or {}).items():
                proxy = (handler or {}).get("Proxy") if isinstance(handler, dict) else None
                out.append((hostport, path, proxy))
        return out

    def has_handler(self, path):
        want = path.rstrip("/")
        return any(p.rstrip("/") == want for _, p, _ in self.handlers())

    def _retry(self, *args):
        rc, out, err = -1, "", ""
        for attempt in range(ATTEMPTS):
            rc, out, err = self.run(*args)
            if rc == 0 or BUSY not in (out + err):
                break
            if attempt + 1 < ATTEMPTS:
                self.sleep(RETRY_DELAY)
        return rc, (err or out).strip()

    def serve_on(self, path, target):
        rc, msg = self._retry("serve", "--bg", "--https=443", "--set-path", path, target)
        if rc != 0:
            return False, msg or f"exit {rc}"
        if not self.has_handler(path):
            return False, f"handler {path} missing from `tailscale serve status --json`"
        return True, ""

    def serve_off(self, path, port=443):
        rc, msg = self._retry("serve", f"--https={port}", "--set-path", path, "off")
        if rc == 0 or NO_HANDLER in msg:
            return True, ""
        return False, msg or f"exit {rc}"

    def cleanup_stale(self, alive=port_listening):
        removed = []
        for hostport, path, proxy in self.handlers():
            if not path.startswith(PREFIX):
                continue
            port = proxy_port(proxy or "")
            if port is not None and alive(port):
                continue
            https = hostport.rpartition(":")[2]
            ok, _ = self.serve_off(path, int(https) if https.isdigit() else 443)
            if ok:
                removed.append(path)
        return removed


class Exposure:
    def __init__(self, requested):
        self.requested = requested
        self.mode = "off"
        self.urls = []
        self.warnings = []
        self.tailscale_path = None
        self.hosts = set()
        self.ts = None

    def teardown(self):
        if not self.tailscale_path or self.ts is None:
            return True, ""
        ok, msg = self.ts.serve_off(self.tailscale_path)
        if ok:
            self.tailscale_path = None
        return ok, msg


def resolve_mode(flag=None, env=None):
    env = os.environ if env is None else env
    value = (flag or env.get("HERDR_REVIEW_EXPOSE") or "auto").strip()
    return value if value in EXPOSE_MODES else None


def _tailnet_ip(exp, ts, port, token, bind_extra):
    ip = ts.ip4() if ts else None
    if not ip:
        exp.warnings.append(NO_TAILNET_IP)
        return exp
    try:
        extra_port = bind_extra(ip)
    except OSError as e:
        exp.warnings.append(f"cannot listen on tailnet IP {ip} ({e}); page is reachable on this Mac only")
        return exp
    exp.mode = "tailnet-ip"
    exp.hosts.add(ip)
    exp.urls.append(f"http://{ip}:{extra_port}{mount_path(token)}/")
    return exp


def expose(mode, port, token, bind_extra, env=None, ts=None):
    exp = Exposure(mode)
    if mode == "off":
        return exp
    if ts is None:
        binary = find_binary(env)
        ts = Tailscale(binary, env=env) if binary else None
    exp.ts = ts
    status = ts.status() if ts else None
    running = bool(status) and status.get("BackendState") == "Running"
    if mode == "auto":
        if not running:
            exp.warnings.append(NOT_AVAILABLE)
            return exp
        mode = "tailscale-serve"
    if mode == "tailnet-ip":
        if not running:
            exp.warnings.append(NOT_AVAILABLE)
            return exp
        return _tailnet_ip(exp, ts, port, token, bind_extra)
    dns = ts.dns_name(status) if running else None
    if not running:
        reason = "tailscale is not running" if ts else "tailscale binary not found"
    elif not dns:
        reason = "no MagicDNS name in `tailscale status --json`"
    else:
        ts.cleanup_stale()
        path = mount_path(token)
        ok, reason = ts.serve_on(path, f"http://127.0.0.1:{port}{path}")
        if ok:
            exp.mode = "tailscale-serve"
            exp.tailscale_path = path
            exp.hosts.add(dns)
            exp.urls.append(f"https://{dns}{path}/")
            return exp
        ts.serve_off(path)
    exp.warnings.append(f"tailscale serve failed ({reason}); falling back to tailnet-ip")
    if not running:
        exp.warnings.append(NOT_AVAILABLE)
        return exp
    return _tailnet_ip(exp, ts, port, token, bind_extra)


def remove_mapping(path, env=None):
    if not path or not path.startswith(PREFIX):
        return True, ""
    binary = find_binary(env)
    if not binary:
        return False, "tailscale binary not found"
    return Tailscale(binary, env=env).serve_off(path)
