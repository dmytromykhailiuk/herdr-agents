import http.client
import json
import os
import queue
import re
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import CLI, FAKES, LIB, IsolatedTestCase  # noqa: E402
from test_review_diff import RepoMixin  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent.review import store  # noqa: E402

DEADLINE = 10
FAKE_DNS = "fake-mac.tail0000.ts.net"
FAKE_HOST = f"{FAKE_DNS}:443"
LOCAL_URL = re.compile(r"^url: http://127\.0\.0\.1:(\d+)/herdr-review/([A-Za-z0-9_-]+)/$")
NOT_AVAILABLE = "warning: tailscale not available; page is reachable on this Mac only"


class Served:
    def __init__(self, proc):
        self.proc = proc
        self.lines = queue.Queue()
        self.seen = []
        self.stderr = []
        threading.Thread(target=self._pump, args=(proc.stdout, self.lines.put), daemon=True).start()
        threading.Thread(target=self._pump, args=(proc.stderr, self.stderr.append), daemon=True).start()

    @staticmethod
    def _pump(stream, put):
        for line in iter(stream.readline, ""):
            put(line.rstrip("\n"))
        put(None)

    def line(self, timeout=DEADLINE):
        try:
            line = self.lines.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(f"no stdout line in {timeout}s; seen {self.seen}; stderr {self.stderr}")
        if line is None:
            raise AssertionError(f"stdout closed; seen {self.seen}; rc {self.proc.poll()}; stderr {self.stderr}")
        self.seen.append(line)
        return line

    def rest(self, timeout=DEADLINE):
        out = []
        end = time.monotonic() + timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0.0, end - time.monotonic()))
            except queue.Empty:
                raise AssertionError(f"stdout not closed in {timeout}s; got {out}")
            if line is None:
                self.seen.extend(out)
                return out
            out.append(line)

    def exit(self, timeout=DEADLINE):
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise AssertionError(f"serve did not exit in {timeout}s; seen {self.seen}; stderr {self.stderr}")


class ReviewCliTestCase(RepoMixin, IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.ts_log = self.root / "tailscale.log"
        self.ts_state = self.root / "tailscale-state.json"
        self.env = self.make_env(
            GIT_CONFIG_GLOBAL=str(self.base_dir / "gitconfig"),
            GIT_CONFIG_NOSYSTEM="1",
            HERDR_REVIEW_TAILSCALE="",
            FAKE_TAILSCALE_LOG=str(self.ts_log),
            FAKE_TAILSCALE_STATE=str(self.ts_state),
        )
        self.repo = self.make_repo(files={"a.py": "".join(f"{i}\n" for i in range(1, 21))})
        self.write(self.repo, "a.py", "".join(f"{i}\n" for i in range(1, 21)).replace("10\n", "ten\n"))
        self.out = str(self.root / "art" / "review-1.json")
        self.draft_path, self.server_path = store.side_paths(self.out)

    def fake_env(self, **extra):
        return dict(self.env, HERDR_REVIEW_TAILSCALE=str(FAKES / "tailscale"), **extra)

    def serve(self, *extra, env=None, repo=None):
        cmd = [sys.executable, str(CLI), "review", "serve", "--repo", str(repo or self.repo), "--out", self.out,
               "--no-open", "--port", "0", *extra]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=env if env is not None else self.env, cwd=str(self.root))
        self.addCleanup(self._reap, proc)
        return Served(proc)

    @staticmethod
    def _reap(proc):
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=DEADLINE)
        except subprocess.TimeoutExpired:
            pass
        for stream in (proc.stdout, proc.stderr):
            if stream:
                stream.close()

    def cli(self, *args, env=None):
        return self.run_cli("review", *args, env=env if env is not None else self.env, timeout=DEADLINE + 5)

    def ready(self, served):
        self.assertEqual(served.line(), "review: ready")
        rec = store.read_json(self.server_path)
        self.assertIsInstance(rec, dict)
        lines = [served.line() for _ in range(len(rec["urls"]) + len(rec["warnings"]))]
        self.assertEqual(lines, [f"url: {u}" for u in rec["urls"]] + [f"warning: {w}" for w in rec["warnings"]])
        m = LOCAL_URL.match(lines[0])
        self.assertIsNotNone(m, lines)
        rec["lines"] = lines
        self.assertEqual((int(m.group(1)), m.group(2)), (rec["port"], rec["token"]))
        return rec

    def request(self, rec, method, sub="", body=None, port=None):
        port = port or rec["port"]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=DEADLINE)
        self.addCleanup(conn.close)
        headers = {"Host": f"127.0.0.1:{port}"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, f"/herdr-review/{rec['token']}/{sub}", body=data, headers=headers)
        resp = conn.getresponse()
        return resp, resp.read()

    def api(self, rec, method, sub, body=None):
        resp, data = self.request(rec, method, sub, body)
        return resp.status, json.loads(data or b"null")

    def put_draft(self, rec):
        status, review = self.api(rec, "GET", "api/review")
        self.assertEqual(status, 200)
        fid = next(f["id"] for f in review["files"] if f["path"] == "a.py")
        draft = {"verdict": "request_changes", "score": 3, "body": "summary",
                 "comments": [{"id": "c1", "file_id": fid, "side": "new", "line": 10, "start_line": 10,
                               "body": "rename ten"}],
                 "viewed": [fid]}
        status, data = self.api(rec, "PUT", "api/draft", draft)
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        return draft

    def ts_calls(self):
        if not self.ts_log.exists():
            return []
        return [json.loads(line) for line in self.ts_log.read_text().splitlines() if line.strip()]

    def ts_handlers(self):
        try:
            data = json.loads(self.ts_state.read_text())
        except (OSError, ValueError):
            return {}
        return ((data.get("Web") or {}).get(FAKE_HOST) or {}).get("Handlers") or {}

    def assert_safe_tailscale_calls(self):
        for argv in self.ts_calls():
            self.assertNotIn("reset", argv)
            self.assertNotIn("--yes", argv)
            if argv and argv[-1] == "off":
                self.assertIn("--set-path", argv, argv)

    def assert_stopped(self, served, reason):
        rc = served.exit()
        self.assertEqual(served.rest(), [f"review: stopped {reason}"])
        self.assertEqual(rc, 4)
        self.assertEqual(store.read_json(self.server_path).get("exited"), reason)


class ServeLifecycleTest(ReviewCliTestCase):
    def test_ready_lines_server_json_url_and_page(self):
        served = self.serve("--expose", "off")
        rec = self.ready(served)
        self.assertEqual(rec["lines"], [f"url: http://127.0.0.1:{rec['port']}/herdr-review/{rec['token']}/"])
        self.assertEqual(rec["pid"], served.proc.pid)
        self.assertEqual(stat.S_IMODE(os.stat(self.server_path).st_mode), 0o600)
        self.assertNotIn("exited", rec)

        res = self.cli("url", "--out", self.out)
        self.assertEqual((res.returncode, res.stdout.splitlines()), (0, rec["lines"]))

        resp, body = self.request(rec, "GET")
        self.assertEqual(resp.status, 200)
        self.assertTrue(resp.getheader("Content-Type").startswith("text/html"))
        self.assertIn(b"<", body)
        self.assertIsNone(served.proc.poll())

    def test_submit_prints_line_and_exits_zero(self):
        served = self.serve("--expose", "off")
        rec = self.ready(served)
        self.put_draft(rec)
        status, data = self.api(rec, "POST", "api/submit",
                                {"verdict": "request_changes", "score": 3, "body": "please fix"})
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        start = time.monotonic()
        rc = served.exit(timeout=5)
        self.assertLessEqual(time.monotonic() - start, 5)
        self.assertEqual(served.rest(), [f"review: submitted {self.out}"])
        self.assertEqual(rc, 0)
        result = json.loads(Path(self.out).read_text())
        self.assertEqual(store.validate_result(result), [])
        self.assertEqual((result["verdict"], result["score"], result["body"]), ("request_changes", 3, "please fix"))
        self.assertEqual([c["body"] for c in result["comments"]], ["rename ten"])
        self.assertEqual(store.read_json(self.server_path).get("exited"), "submitted")

    def test_empty_diff_exits_3_without_out(self):
        clean = self.make_repo(name="clean")
        served = self.serve("--expose", "off", repo=clean)
        rc = served.exit()
        self.assertEqual(served.rest(), ["review: empty diff"])
        self.assertEqual(rc, 3)
        self.assertFalse(os.path.exists(self.out))
        self.assertEqual(store.read_json(self.server_path).get("exited"), "empty-diff")

    def test_git_error_exits_3(self):
        plain = self.base_dir / "not-a-repo"
        plain.mkdir()
        served = self.serve("--expose", "off", repo=plain)
        rc = served.exit()
        lines = served.rest()
        self.assertEqual(rc, 3)
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("review: git error: "), lines)
        self.assertFalse(os.path.exists(self.out))

    def test_usage_error_exits_2(self):
        res = self.cli("serve", "--repo", str(self.repo), "--out", str(self.root / "x.txt"), "--no-open",
                       "--expose", "off")
        self.assertEqual(res.returncode, 2, res.stderr)
        self.assertFalse((self.root / "x.txt").exists())


class StopTest(ReviewCliTestCase):
    def test_review_stop_then_url_reports_not_running(self):
        served = self.serve("--expose", "off")
        rec = self.ready(served)
        res = self.cli("stop", "--out", self.out)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.splitlines(), [f"review: stop sent to pid {rec['pid']}"])
        self.assert_stopped(served, "stop")

        start = time.monotonic()
        res = self.cli("url", "--out", self.out, "--wait", "8")
        self.assertEqual(res.returncode, 4, res.stdout)
        self.assertLess(time.monotonic() - start, 6)
        self.assertNotIn("url:", res.stdout)

    def test_stop_when_nothing_ran(self):
        res = self.cli("stop", "--out", self.out)
        self.assertEqual(res.returncode, 0)
        self.assertTrue(res.stdout.startswith("review: not running"), res.stdout)

    def test_sigterm_exits_4(self):
        served = self.serve("--expose", "off")
        self.ready(served)
        served.proc.send_signal(signal.SIGTERM)
        self.assert_stopped(served, "signal")

    def test_sighup_exits_4(self):
        served = self.serve("--expose", "off")
        self.ready(served)
        served.proc.send_signal(signal.SIGHUP)
        self.assert_stopped(served, "signal")

    def test_sigint_exits_4(self):
        served = self.serve("--expose", "off")
        self.ready(served)
        served.proc.send_signal(signal.SIGINT)
        self.assert_stopped(served, "signal")

    def test_idle_timeout_exits_4(self):
        served = self.serve("--expose", "off", "--idle-timeout", "1")
        self.ready(served)
        self.assert_stopped(served, "idle-timeout")


class DraftRestoreTest(ReviewCliTestCase):
    def test_draft_survives_restart_with_same_out(self):
        served = self.serve("--expose", "off")
        rec = self.ready(served)
        self.put_draft(rec)
        status, before = self.api(rec, "GET", "api/review")
        self.assertEqual(status, 200)
        self.assertEqual(stat.S_IMODE(os.stat(self.draft_path).st_mode), 0o600)
        self.assertEqual(self.cli("stop", "--out", self.out).returncode, 0)
        self.assert_stopped(served, "stop")

        again = self.serve("--expose", "off")
        rec2 = self.ready(again)
        self.assertNotEqual(rec2["token"], rec["token"])
        status, after = self.api(rec2, "GET", "api/review")
        self.assertEqual(status, 200)
        self.assertEqual(after["draft"], before["draft"])
        self.assertEqual([c["body"] for c in after["draft"]["comments"]], ["rename ten"])
        self.assertFalse(after["submitted"])


class TailscaleTest(ReviewCliTestCase):
    def serve_cmd(self, rec):
        path = f"/herdr-review/{rec['token']}"
        return ["serve", "--bg", "--https=443", "--set-path", path, f"http://127.0.0.1:{rec['port']}{path}"]

    def off_cmd(self, token):
        return ["serve", "--https=443", "--set-path", f"/herdr-review/{token}", "off"]

    def test_tailscale_serve_mapping_and_stop(self):
        served = self.serve("--expose", "tailscale-serve", env=self.fake_env())
        rec = self.ready(served)
        path = f"/herdr-review/{rec['token']}"
        self.assertEqual(rec["lines"][1:], [f"url: https://{FAKE_DNS}{path}/"])
        self.assertEqual((rec["expose"], rec["tailscale_path"]), ("tailscale-serve", path))
        self.assertIn(self.serve_cmd(rec), self.ts_calls())
        self.assertIn(path, self.ts_handlers())

        res = self.cli("stop", "--out", self.out, env=self.fake_env())
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assert_stopped(served, "stop")
        self.assertIn(self.off_cmd(rec["token"]), self.ts_calls())
        self.assertNotIn(path, self.ts_handlers())
        self.assert_safe_tailscale_calls()

    def test_stale_review_handler_on_dead_port_is_removed_at_start(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            dead = s.getsockname()[1]
        state = {"TCP": {"443": {"HTTPS": True}}, "Web": {FAKE_HOST: {"Handlers": {
            "/": {"Proxy": "http://127.0.0.1:7317"},
            "/herdr-review/old": {"Proxy": f"http://127.0.0.1:{dead}/herdr-review/old"},
        }}}}
        self.ts_state.write_text(json.dumps(state))
        served = self.serve("--expose", "tailscale-serve", env=self.fake_env())
        rec = self.ready(served)
        handlers = self.ts_handlers()
        self.assertNotIn("/herdr-review/old", handlers)
        self.assertIn("/", handlers)
        self.assertIn(f"/herdr-review/{rec['token']}", handlers)
        self.assertIn(self.off_cmd("old"), self.ts_calls())
        self.assert_safe_tailscale_calls()

    def test_stop_after_server_died_removes_mapping(self):
        served = self.serve("--expose", "tailscale-serve", env=self.fake_env())
        rec = self.ready(served)
        path = f"/herdr-review/{rec['token']}"
        served.proc.kill()
        served.exit()
        self.assertIn(path, self.ts_handlers())
        self.assertNotIn("exited", store.read_json(self.server_path))

        res = self.cli("stop", "--out", self.out, env=self.fake_env())
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn(f"removed tailscale mapping {path}", res.stdout)
        self.assertIn(self.off_cmd(rec["token"]), self.ts_calls())
        self.assertNotIn(path, self.ts_handlers())
        self.assert_safe_tailscale_calls()

    def test_serve_failure_falls_back_to_tailnet_ip(self):
        env = self.fake_env(FAKE_TAILSCALE_SERVE_FAIL="1", FAKE_TAILSCALE_IP="127.0.0.1")
        served = self.serve("--expose", "tailscale-serve", env=env)
        rec = self.ready(served)
        token = rec["token"]
        urls = [ln for ln in rec["lines"] if ln.startswith("url: ")]
        warnings = [ln for ln in rec["lines"] if ln.startswith("warning: ")]
        self.assertEqual(len(urls), 2, rec["lines"])
        m = re.match(rf"^url: http://127\.0\.0\.1:(\d+)/herdr-review/{re.escape(token)}/$", urls[1])
        self.assertIsNotNone(m, urls)
        self.assertNotEqual(int(m.group(1)), rec["port"])
        self.assertTrue(any(w.startswith("warning: tailscale serve failed") for w in warnings), warnings)
        self.assertEqual(rec["expose"], "tailnet-ip")
        self.assertIsNone(rec["tailscale_path"])
        resp, _ = self.request(rec, "GET", port=int(m.group(1)))
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.ts_handlers(), {})
        self.assert_safe_tailscale_calls()

    def test_auto_without_running_backend_warns_and_never_serves(self):
        env = self.fake_env(FAKE_TAILSCALE_STATUS_JSON=json.dumps({"BackendState": "Stopped"}))
        served = self.serve("--expose", "auto", env=env)
        rec = self.ready(served)
        self.assertEqual(rec["lines"][1:], [NOT_AVAILABLE])
        self.assertEqual(rec["expose"], "off")
        calls = self.ts_calls()
        self.assertIn(["status", "--json"], calls)
        self.assertFalse([c for c in calls if c and c[0] == "serve"], calls)

    def test_no_tailscale_binary_auto_warns(self):
        served = self.serve(env=self.env)
        rec = self.ready(served)
        self.assertEqual(rec["lines"][1:], [NOT_AVAILABLE])
        self.assertEqual(self.ts_calls(), [])


if __name__ == "__main__":
    unittest.main()
