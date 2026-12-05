import http.client
import json
import os
import queue
import stat
import subprocess
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import CLI, LIB  # noqa: E402
from test_review_diff import RepoMixin  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent.review import diff, server, store  # noqa: E402

TOKEN = "Tok3n_abcdefghijKLMNOPq"
DEADLINE = 10


class ServerTestCase(RepoMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.secret = self.base_dir / "secret.txt"
        self.secret.write_text("TOP SECRET\n")
        self.repo = self.make_repo(files={"a.py": "".join(f"{i}\n" for i in range(1, 31)), "keep.py": "k\n"})
        self.write(self.repo, "a.py", "".join(f"{i}\n" for i in range(1, 31)).replace("10\n", "ten\n"))
        self.write(self.repo, "big.txt", "".join(f"{i}\n" for i in range(3005)))
        os.symlink(str(self.secret), self.repo / "link.txt")
        self.assets = self.base_dir / "assets"
        (self.assets / "vendor").mkdir(parents=True)
        (self.assets / "index.html").write_text("<!doctype html><title>t</title>")
        (self.assets / "app.css").write_text("body{}")
        (self.assets / "vendor" / "x.js").write_text("1;")
        (self.assets / "vendor" / "VERSION").write_text("11.0.0\n")
        self.out = str(self.base_dir / "art" / "review-1.json")
        self.start_app()

    def start_app(self):
        review = diff.collect([str(self.repo)])
        self.ids = {f.path: f.id for f in review.files}
        self.store = store.Store(self.out, review, "T")
        self.store.restore()
        self.app = server.App(review, self.store, TOKEN, assets_dir=self.assets)
        self.port = self.app.bind("127.0.0.1", 0).server_address[1]
        self.app.start()
        self.addCleanup(self.app.close)

    def request(self, method, path, body=None, headers=None, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=DEADLINE)
        self.addCleanup(conn.close)
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        if body is not None and not raw:
            body = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        hdrs.update(headers or {})
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        return resp, data

    def api(self, method, sub, body=None, headers=None):
        resp, data = self.request(method, f"/herdr-review/{TOKEN}/{sub}", body, headers)
        try:
            return resp.status, json.loads(data or b"null"), resp
        except ValueError:
            return resp.status, data, resp


class RoutingTest(ServerTestCase):
    def test_index_and_assets(self):
        resp, data = self.request("GET", f"/herdr-review/{TOKEN}/")
        self.assertEqual((resp.status, resp.getheader("Content-Type")), (200, "text/html; charset=utf-8"))
        self.assertIn(b"<title>", data)
        for sub, ctype in (("assets/app.css", "text/css; charset=utf-8"),
                           ("assets/vendor/x.js", "text/javascript; charset=utf-8"),
                           ("assets/vendor/VERSION", "text/plain; charset=utf-8")):
            resp, _ = self.request("GET", f"/herdr-review/{TOKEN}/{sub}")
            self.assertEqual((resp.status, resp.getheader("Content-Type")), (200, ctype), sub)
            self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(resp.getheader("Referrer-Policy"), "no-referrer")

    def test_missing_and_traversing_assets_are_404(self):
        for sub in ("assets/nope.js", "assets/../../store.py", "assets/%2e%2e/secret.txt", "assets/vendor/",
                    "assets/", "nope"):
            resp, _ = self.request("GET", f"/herdr-review/{TOKEN}/{sub}")
            self.assertEqual(resp.status, 404, sub)
        (self.assets / "index.html").unlink()
        resp, _ = self.request("GET", f"/herdr-review/{TOKEN}/")
        self.assertEqual(resp.status, 404)

    def test_token_required(self):
        for path in ("/", "/api/review", "/herdr-review/", "/herdr-review/api/review",
                     "/herdr-review/wrongtoken/api/review", f"/herdr-review/{TOKEN}x/api/review",
                     f"/x/herdr-review/{TOKEN}/api/review", f"/herdr-review//{TOKEN}/api/review",
                     f"/herdr-review/{TOKEN[:-1]}/"):
            resp, _ = self.request("GET", path)
            self.assertEqual(resp.status, 404, path)

    def test_redirect_without_trailing_slash(self):
        resp, _ = self.request("GET", f"/herdr-review/{TOKEN}")
        self.assertEqual((resp.status, resp.getheader("Location")), (301, f"/herdr-review/{TOKEN}/"))

    def test_host_checks(self):
        for host, code in (("evil.example", 403), (f"evil.example:{self.port}", 403), ("127.0.0.1", 200),
                           (f"localhost:{self.port}", 200), (f"127.0.0.1:{self.port + 1}", 403), ("", 403),
                           ("127.0.0.1:abc", 403), (f"[::1]:{self.port}", 200), ("fake.ts.net", 403)):
            resp, _ = self.request("GET", f"/herdr-review/{TOKEN}/api/review", headers={"Host": host})
            self.assertEqual(resp.status, code, host)
        self.app.hosts.add("fake.ts.net")
        self.app.tls_hosts.add("fake.ts.net")
        for host in ("fake.ts.net", "fake.ts.net:443", "FAKE.ts.net."):
            resp, _ = self.request("GET", f"/herdr-review/{TOKEN}/api/review", headers={"Host": host})
            self.assertEqual(resp.status, 200, host)

    def test_origin_checks_on_writes(self):
        d = store.empty_draft()
        for origin, code in (("http://evil.example", 403), (f"http://evil.example:{self.port}", 403),
                             ("null", 403), (f"http://127.0.0.1:{self.port}", 200), ("http://localhost", 200),
                             (f"https://127.0.0.1:{self.port + 1}", 403)):
            status, _, _ = self.api("PUT", "api/draft", d, headers={"Origin": origin})
            self.assertEqual(status, code, origin)
        self.app.hosts.add("fake.ts.net")
        self.app.tls_hosts.add("fake.ts.net")
        status, _, _ = self.api("PUT", "api/draft", d, headers={"Origin": "https://fake.ts.net"})
        self.assertEqual(status, 200)

    def test_origin_checks_on_submit(self):
        body = {"verdict": "approve", "score": 5}
        for origin in ("http://evil.example", "null"):
            status, _, _ = self.api("POST", "api/submit", body, headers={"Origin": origin})
            self.assertEqual(status, 403, origin)
            self.assertFalse(os.path.exists(self.out))
            self.assertIsNone(self.app.reason)
        status, _, _ = self.api("POST", "api/submit", body, headers={"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(status, 200)
        self.assertTrue(os.path.exists(self.out))

    def test_methods_and_content_type(self):
        self.assertEqual(self.api("GET", "api/draft")[0], 405)
        self.assertEqual(self.api("POST", "api/review", {})[0], 405)
        resp, _ = self.request("PUT", f"/herdr-review/{TOKEN}/api/draft", body=b"{}",
                               headers={"Content-Type": "text/plain"}, raw=True)
        self.assertEqual(resp.status, 415)
        resp, _ = self.request("PUT", f"/herdr-review/{TOKEN}/api/draft", body=b"{nope",
                               headers={"Content-Type": "application/json; charset=utf-8"}, raw=True)
        self.assertEqual(resp.status, 400)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=DEADLINE)
        self.addCleanup(conn.close)
        conn.putrequest("PUT", f"/herdr-review/{TOKEN}/api/draft", skip_host=True)
        conn.putheader("Host", f"127.0.0.1:{self.port}")
        conn.putheader("Content-Type", "application/json")
        self.assertEqual(server.MAX_BODY, 2 * 1024 * 1024)
        conn.putheader("Content-Length", str(server.MAX_BODY + 1))
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 413)

    def test_api_review_shape(self):
        status, data, resp = self.api("GET", "api/review")
        self.assertEqual(status, 200)
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")
        self.assertEqual(store.validate_review_payload(data), [])
        files = {f["path"]: f for f in data["files"]}
        self.assertEqual(set(files), {"a.py", "big.txt", "link.txt"})
        self.assertTrue(files["big.txt"]["too_large"])
        self.assertEqual(files["big.txt"]["hunks"], [])
        self.assertFalse(data["submitted"])
        self.assertEqual(data["draft"], store.empty_draft())

    def test_filediff(self):
        status, data, _ = self.api("GET", f"api/filediff?id={self.ids['big.txt']}")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["hunks"][0]["lines"]), 3005)
        self.assertEqual(self.api("GET", "api/filediff?id=nope")[0], 404)

    def test_file_endpoint(self):
        fid = self.ids["a.py"]
        status, data, _ = self.api("GET", f"api/file?id={fid}&side=new&start=9&end=11")
        self.assertEqual((status, data), (200, {"lines": ["9", "ten", "11"], "total": 30}))
        status, data, _ = self.api("GET", f"api/file?id={fid}&side=old&start=10&end=10")
        self.assertEqual((status, data), (200, {"lines": ["10"], "total": 30}))
        status, data, _ = self.api("GET", f"api/file?id={fid}&side=new&start=29&end=40")
        self.assertEqual(data["lines"], ["29", "30"])
        for q in ("side=mid&start=1&end=2", "side=new&start=0&end=2", "side=new&start=3&end=2",
                  "side=new&start=a&end=2"):
            self.assertEqual(self.api("GET", f"api/file?id={fid}&{q}")[0], 422, q)

    def test_file_endpoint_rejects_files_outside_diff_and_symlinks(self):
        self.assertEqual(self.api("GET", "api/file?id=nope&side=new&start=1&end=5")[0], 404)
        keep = diff.file_id(str(self.repo), "keep.py")
        self.assertEqual(self.api("GET", f"api/file?id={keep}&side=new&start=1&end=5")[0], 404)
        status, data, _ = self.api("GET", f"api/file?id={self.ids['link.txt']}&side=new&start=1&end=5")
        self.assertEqual(status, 200)
        self.assertEqual(data["lines"], [str(self.secret)])
        self.assertNotIn("TOP SECRET", json.dumps(data))

    def test_file_endpoint_new_side_symlink_swapped_after_start(self):
        fid = self.ids["a.py"]
        (self.repo / "a.py").unlink()
        os.symlink(str(self.secret), self.repo / "a.py")
        status, data, _ = self.api("GET", f"api/file?id={fid}&side=new&start=1&end=5")
        self.assertNotIn("TOP SECRET", json.dumps(data))


class DraftSubmitTest(ServerTestCase):
    def draft(self, **kw):
        d = store.empty_draft()
        d["comments"] = [{"id": "c1", "file_id": self.ids["a.py"], "side": "new", "line": 10, "start_line": 9,
                          "body": "rename"}]
        d.update(kw)
        return d

    def test_invalid_drafts_are_422(self):
        bad = self.draft()
        bad["comments"][0]["side"] = "middle"
        status, data, _ = self.api("PUT", "api/draft", bad)
        self.assertEqual(status, 422)
        self.assertTrue(data["problems"])
        unknown = self.draft()
        unknown["comments"][0]["file_id"] = "nope"
        self.assertEqual(self.api("PUT", "api/draft", unknown)[0], 422)
        self.assertEqual(self.api("PUT", "api/draft", self.draft(score=7))[0], 422)

    def test_invalid_submit_is_422(self):
        for body in ({"score": 3}, {"verdict": "approve"}, {"verdict": "request_changes", "score": 2, "body": ""},
                     {"verdict": "comment", "score": 2}, []):
            status, data, _ = self.api("POST", "api/submit", body)
            self.assertEqual(status, 422, body)
            self.assertIn("error", data)
        self.assertFalse(os.path.exists(self.out))
        self.assertIsNone(self.app.reason)

    def test_submit_then_409(self):
        status, data, _ = self.api("PUT", "api/draft", self.draft())
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"] and data["updated_at"])
        self.assertEqual(stat.S_IMODE(os.stat(self.store.draft_path).st_mode), 0o600)
        status, data, _ = self.api("POST", "api/submit", {"verdict": "request_changes", "score": 3, "body": ""})
        self.assertEqual((status, data), (200, {"ok": True, "result_file": self.out}))
        self.assertEqual(self.app.reason, "submitted")
        self.assertTrue(self.app.done.is_set())
        result = json.loads(Path(self.out).read_text())
        self.assertEqual(store.validate_result(result), [])
        texts = [e["text"] for e in result["comments"][0]["excerpt"]]
        self.assertEqual(texts, ["7", "8", "9", "10", "ten"])
        self.assertEqual(self.api("PUT", "api/draft", self.draft())[0], 409)
        self.assertEqual(self.api("POST", "api/submit", {"verdict": "approve", "score": 5})[0], 409)
        self.assertTrue(self.api("GET", "api/review")[1]["submitted"])

    def test_draft_restored_after_restart(self):
        d = self.draft(verdict="comment", score=4, body="summary", viewed=[self.ids["a.py"]])
        self.assertEqual(self.api("PUT", "api/draft", d)[0], 200)
        before = self.api("GET", "api/review")[1]["draft"]
        self.app.close()
        self.start_app()
        after = self.api("GET", "api/review")[1]["draft"]
        self.assertEqual(after, before)
        self.assertEqual(after["body"], "summary")

    def test_idle_timeout(self):
        self.app.idle_timeout = 0.3
        self.assertEqual(self.app.wait(), "idle-timeout")


class CliProcessTest(RepoMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.repo = self.make_repo()
        self.out = str(self.base_dir / "art" / "review-1.json")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("HERDR_", "FAKE_TAILSCALE"))}
        self.env.update(HERDR_REVIEW_TAILSCALE="", PYTHONDONTWRITEBYTECODE="1")

    def cli(self, *args, timeout=DEADLINE):
        return subprocess.run([sys.executable, str(CLI), "review", *args], env=self.env, capture_output=True,
                              text=True, timeout=timeout)

    def start(self, *extra):
        proc = subprocess.Popen([sys.executable, str(CLI), "review", "serve", "--repo", str(self.repo), "--out",
                                 self.out, "--no-open", "--port", "0", *extra], env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.reap, proc)
        lines = queue.Queue()

        def reader():
            for line in proc.stdout:
                lines.put(line.rstrip("\n"))
            lines.put(None)

        threading.Thread(target=reader, daemon=True).start()
        return proc, lines

    def reap(self, proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(DEADLINE)
        for stream in (proc.stdout, proc.stderr):
            stream.close()

    def next_line(self, lines):
        return lines.get(timeout=DEADLINE)

    def test_help_lists_every_flag(self):
        expected = {"serve": ["--repo", "--base", "--out", "--title", "--expose", "--port", "--no-open",
                              "--idle-timeout"],
                    "url": ["--out", "--wait"], "stop": ["--out"]}
        for sub, flags in expected.items():
            r = self.cli(sub, "--help")
            self.assertEqual(r.returncode, 0, r.stderr)
            for flag in flags:
                self.assertIn(flag, r.stdout, (sub, flag))
        r = self.cli("--help")
        self.assertEqual(r.returncode, 0)
        top = subprocess.run([sys.executable, str(CLI), "--help"], env=self.env, capture_output=True, text=True,
                             timeout=DEADLINE)
        self.assertIn("review", top.stdout)

    def test_usage_errors_exit_2(self):
        self.assertEqual(self.cli("serve", "--repo", str(self.repo), "--out", str(self.base_dir / "x.txt")).returncode,
                         2)
        self.assertEqual(self.cli("serve", "--out", self.out).returncode, 2)
        self.assertEqual(self.cli("serve", "--repo", str(self.base_dir / "missing"), "--out", self.out).returncode, 2)
        self.assertEqual(self.cli("serve", "--repo", str(self.repo), "--out", self.out, "--expose", "x").returncode, 2)
        self.assertEqual(self.cli("bogus").returncode, 2)

    def test_empty_diff_exit_3(self):
        r = self.cli("serve", "--repo", str(self.repo), "--out", self.out, "--no-open", "--expose", "off")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(r.stdout.splitlines(), ["review: empty diff"])
        self.assertFalse(os.path.exists(self.out))
        r = self.cli("url", "--out", self.out, "--wait", "5")
        self.assertEqual(r.returncode, 4)

    def test_git_error_exit_3(self):
        plain = self.base_dir / "plain"
        plain.mkdir()
        r = self.cli("serve", "--repo", str(plain), "--out", self.out, "--no-open", "--expose", "off")
        self.assertEqual(r.returncode, 3)
        self.assertTrue(r.stdout.startswith("review: git error"), r.stdout)

    def test_serve_url_submit(self):
        self.write(self.repo, "a.py", "a\nB\nc\n")
        proc, lines = self.start("--expose", "off")
        self.assertEqual(self.next_line(lines), "review: ready")
        url_line = self.next_line(lines)
        self.assertRegex(url_line, r"^url: http://127\.0\.0\.1:\d+/herdr-review/[A-Za-z0-9_-]{22}/$")
        url = url_line[len("url: "):]
        info = json.loads(Path(store.side_paths(self.out)[1]).read_text())
        self.assertEqual(stat.S_IMODE(os.stat(store.side_paths(self.out)[1]).st_mode), 0o600)
        self.assertEqual(info["pid"], proc.pid)
        self.assertIn(f":{info['port']}/herdr-review/{info['token']}/", url)
        self.assertEqual((info["expose"], info["tailscale_path"], info["urls"]), ("off", None, [url]))
        r = self.cli("url", "--out", self.out)
        self.assertEqual((r.returncode, r.stdout), (0, url_line + "\n"))
        port = info["port"]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=DEADLINE)
        self.addCleanup(conn.close)
        base = f"/herdr-review/{info['token']}/"
        conn.request("GET", base + "api/review")
        review = json.loads(conn.getresponse().read())
        fid = review["files"][0]["id"]
        body = json.dumps({"verdict": "approve", "score": 5, "body": "", "comments": [
            {"id": "c1", "file_id": fid, "side": "new", "line": 2, "start_line": None, "body": "nice"}],
            "viewed": []})
        conn.request("PUT", base + "api/draft", body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200, resp.read())
        resp.read()
        conn.request("POST", base + "api/submit", body=json.dumps({"verdict": "approve", "score": 5, "body": "ok"}),
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        resp.read()
        self.assertEqual(self.next_line(lines), f"review: submitted {self.out}")
        self.assertEqual(proc.wait(DEADLINE), 0)
        self.assertEqual(store.validate_result(json.loads(Path(self.out).read_text())), [])
        r = self.cli("url", "--out", self.out, "--wait", "5")
        self.assertEqual(r.returncode, 4)

    def test_stop_exits_4(self):
        self.write(self.repo, "a.py", "changed\n")
        proc, lines = self.start("--expose", "off")
        self.assertEqual(self.next_line(lines), "review: ready")
        self.next_line(lines)
        r = self.cli("stop", "--out", self.out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.next_line(lines), "review: stopped stop")
        self.assertEqual(proc.wait(DEADLINE), 4)
        self.assertFalse(os.path.exists(self.out))

    def test_auto_without_tailscale_warns(self):
        self.write(self.repo, "a.py", "changed\n")
        proc, lines = self.start()
        got = [self.next_line(lines) for _ in range(3)]
        self.assertEqual(got[0], "review: ready")
        self.assertTrue(got[1].startswith("url: http://127.0.0.1:"))
        self.assertEqual(got[2], "warning: tailscale not available; page is reachable on this Mac only")
        proc.terminate()
        self.assertEqual(self.next_line(lines), "review: stopped signal")
        self.assertEqual(proc.wait(DEADLINE), 4)


if __name__ == "__main__":
    unittest.main()
