import copy
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import CLI, LIB, SCRUB_PREFIXES  # noqa: E402
from test_review_diff import RepoMixin  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent.review import diff, server, store  # noqa: E402

ASSETS = LIB / "herdragent" / "review" / "assets"
TOKEN = "Tok3n_abcdefghijKLMNOPq"
DEADLINE = 10
API_NAMES = {"review", "filediff", "file", "draft", "submit"}
API_URL = re.compile(r"^\./api/(review|filediff|file|draft|submit)(\?.*)?$")
CTYPES = {
    ".html": "text/html",
    ".js": "javascript",
    ".css": "text/css",
}


def lines(n, changes=None):
    changes = changes or {}
    return "".join(f"{changes.get(i, f'line {i}')}\n" for i in range(1, n + 1))


def load_fixture():
    return json.loads((ASSETS / "fixture.json").read_text(encoding="utf-8"))


class ContractCase(RepoMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.demo = self.make_repo(name="review-demo", files={
            "src/server.py": lines(100),
            "src/markdown.js": lines(20),
            "README.md": "readme\n",
        })
        self.write(self.demo, "src/server.py", lines(100, {8: "limit = 2 * MiB", 9: "TOKEN_BYTES = 16",
                                                          94: "send(length)", 95: "send(cache)"}))
        self.write(self.demo, "src/markdown.js", lines(20, {5: "function renderParagraphs() {}"}))
        self.cost = self.make_repo(name="agent-cost", files={"README.md": lines(10)})
        self.write(self.cost, "README.md", lines(10, {7: "Use --port 0 for a free port."}))
        self.out = self.base_dir / "art" / "review-1.json"

    def collect(self):
        review = diff.collect([str(self.demo), str(self.cost)])
        self.ids = {(f.repo, f.path): f.id for f in review.files}
        return review

    def start_app(self):
        review = self.collect()
        self.store = store.Store(str(self.out), review, "T")
        self.store.restore()
        self.app = server.App(review, self.store, TOKEN)
        self.port = self.app.bind("127.0.0.1", 0).server_address[1]
        self.app.start()
        self.addCleanup(self.app.close)

    def request(self, method, sub, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=DEADLINE)
        self.addCleanup(conn.close)
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        if body is not None:
            body = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        conn.request(method, f"/herdr-review/{TOKEN}/{sub}", body=body, headers=hdrs)
        resp = conn.getresponse()
        return resp, resp.read()

    def api(self, method, sub, body=None):
        resp, data = self.request(method, sub, body)
        return resp.status, json.loads(data or b"null")

    def fixture_draft(self):
        draft = copy.deepcopy(load_fixture()["draft"])
        for c in draft["comments"]:
            c["file_id"] = self.ids[(c["repo"], c["path"])]
        draft["viewed"] = [self.ids[("agent-cost", "README.md")]]
        return draft


class StaticAssetsTest(ContractCase):
    def setUp(self):
        super().setUp()
        self.start_app()

    def test_index_and_referenced_assets_are_served(self):
        html = (ASSETS / "index.html").read_text(encoding="utf-8")
        refs = re.findall(r'(?:href|src)="(\./assets/[^"]+)"', html)
        self.assertIn("./assets/app.js", refs)
        self.assertIn("./assets/app.css", refs)
        self.assertTrue(any("/vendor/" in r for r in refs))
        resp, data = self.request("GET", "")
        self.assertEqual(resp.status, 200)
        self.assertIn("text/html", resp.getheader("Content-Type"))
        self.assertEqual(data, html.encode("utf-8"))
        for ref in refs:
            with self.subTest(ref=ref):
                resp, data = self.request("GET", ref[2:])
                self.assertEqual(resp.status, 200)
                ctype = CTYPES[os.path.splitext(ref)[1]]
                self.assertIn(ctype, resp.getheader("Content-Type"))
                self.assertEqual(data, (ASSETS / ref[len("./assets/"):]).read_bytes())

    def test_index_html_has_only_relative_urls(self):
        html = (ASSETS / "index.html").read_text(encoding="utf-8")
        self.assertNotRegex(html, r"https?://|//[a-z0-9.-]+\.[a-z]{2,}")
        markup = re.sub(r"<script>.*?</script>", "", html, flags=re.S)
        for url in re.findall(r'(?:href|src)="([^"]*)"', markup):
            with self.subTest(url=url):
                self.assertTrue(url.startswith("./") or url.startswith("data:"), url)

    def test_vendor_files_listed_in_version_exist(self):
        for name in ("highlight.min.js", "github.min.css", "github-dark.min.css", "VERSION"):
            with self.subTest(name=name):
                resp, _ = self.request("GET", f"assets/vendor/{name}")
                self.assertEqual(resp.status, 200)


class AppJsTest(unittest.TestCase):
    def setUp(self):
        self.js = (ASSETS / "app.js").read_text(encoding="utf-8")

    def test_api_urls_are_relative_and_known(self):
        literals = re.findall(r"""(['"`])(\.?/?[^'"`\n]*\bapi/[^'"`\n]*)\1""", self.js)
        self.assertTrue(literals)
        seen = set()
        for _, lit in literals:
            with self.subTest(url=lit):
                m = API_URL.match(lit)
                self.assertIsNotNone(m, f"{lit!r} is not ./api/<review|filediff|file|draft|submit>")
                seen.add(m.group(1))
        self.assertEqual(seen, API_NAMES)

    def test_no_absolute_request_urls(self):
        for m in re.finditer(r"\bfetch\(\s*([^),]+)", self.js):
            with self.subTest(arg=m.group(1)):
                self.assertNotRegex(m.group(1), r"""^\s*['"`](/|https?:)""")
        self.assertNotRegex(self.js, r"""(?:fetch|api)\(\s*['"`]/""")

    def test_popover_children_are_filtered_before_replace_children(self):
        self.assertNotRegex(self.js, r"replaceChildren\(\s*\.\.\.children\s*\)")
        self.assertRegex(self.js, r"replaceChildren\(\s*\.\.\.children\.filter\(Boolean\)\s*\)")

    def test_h_skips_empty_children(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        start = self.js.index("  function h(tag, props, ...kids) {")
        end = self.js.index("  function icon(", start)
        script = (
            "class Node { constructor(t){this.tag=t;this.kids=[];} append(...c){this.kids.push(...c);} }\n"
            "const document = { createElement: (t) => new Node(t) };\n"
            + self.js[start:end]
            + "\nconst n = h('div', null, null, undefined, false, 'a', [null, 'b']);\n"
            "console.log(JSON.stringify(n.kids));\n"
        )
        proc = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=DEADLINE)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), ["a", "b"])

    def test_review_popover_is_modal(self):
        self.assertRegex(self.js, r"role: 'dialog',\s*'aria-modal': 'true'")

    def test_write_preview_buttons_use_pressed_state_not_tab_roles(self):
        self.assertNotIn("role: 'tab'", self.js)
        self.assertNotIn("role: 'tablist'", self.js)
        self.assertNotIn("aria-selected", self.js)
        self.assertEqual(len(re.findall(r"class: 'md-tab' \+ .*'aria-pressed'", self.js)), 4)

    def test_focus_moves_into_and_back_from_overlays(self):
        self.assertRegex(self.js, r"function setDrawer\(open, moveFocus\)")
        self.assertIn("document.querySelector('.files-btn')", self.js)
        self.assertRegex(self.js, r"case 'close-drawer':\s*setDrawer\(false, true\)")
        self.assertRegex(self.js, r"setDrawer\(false, true\);\s*}\s*return;")

    def test_touch_hint_is_dismissable_and_remembered(self):
        self.assertIn("Tap a line number to comment", self.js)
        self.assertIn("act: 'dismiss-hint'", self.js)
        self.assertRegex(self.js, r"case 'dismiss-hint':\s*writeLS\(LS\.tapHint, true\)")
        self.assertIn("(hover: none)", self.js)

    def test_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        proc = subprocess.run([node, "--check", str(ASSETS / "app.js")], capture_output=True, text=True,
                              timeout=DEADLINE)
        self.assertEqual(proc.returncode, 0, proc.stderr)


class AppCssTest(unittest.TestCase):
    def setUp(self):
        self.css = (ASSETS / "app.css").read_text(encoding="utf-8")

    def rule(self, selector):
        m = re.search(r"(?m)^" + re.escape(selector) + r" \{([^}]*)\}", self.css)
        self.assertIsNotNone(m, selector)
        return m.group(1)

    def test_add_line_comment_stays_focusable_when_hidden(self):
        body = self.rule(".add-line-comment")
        self.assertNotRegex(body, r"display:\s*none")
        self.assertRegex(body, r"opacity:\s*0")
        self.assertNotRegex(self.css, r"(?s)\.add-line-comment[^{]*\{[^}]*display:\s*none")

    def test_add_line_comment_is_stacked_above_code_cell_and_hit_testable(self):
        body = self.rule(".add-line-comment")
        self.assertRegex(body, r"position:\s*absolute")
        self.assertRegex(body, r"z-index:\s*\d+")
        self.assertNotRegex(body, r"pointer-events:\s*none")
        for m in re.finditer(r"(?m)^(?!  )([^\n{]*\.add-line-comment[^\n{]*) \{([^}]*)\}", self.css):
            self.assertNotRegex(m.group(2), r"pointer-events:\s*none", m.group(1))

    def test_add_line_comment_is_revealed_by_focus(self):
        self.assertIn(".line-row:focus-within .add-line-comment", self.css)
        self.assertIn(".add-line-comment:focus-visible", self.css)
        self.assertIn(".diff-split .line-row .blob-code:focus-within .add-line-comment", self.css)

    def test_touch_line_number_target_is_at_least_44px(self):
        m = re.search(r"@media \(hover: none\) \{.*?--num-min:\s*(\d+)px", self.css, re.S)
        self.assertIsNotNone(m)
        self.assertGreaterEqual(int(m.group(1)), 44)
        js = (ASSETS / "app.js").read_text(encoding="utf-8")
        self.assertEqual(js.count("var(--num-min, 0px)"), 2)


class FixtureContractTest(ContractCase):
    def test_fixture_passes_backend_validator(self):
        self.assertEqual(store.validate_review_payload(load_fixture()), [])

    def test_fixture_keys_match_review_endpoint(self):
        self.start_app()
        status, payload = self.api("GET", "api/review")
        self.assertEqual(status, 200)
        self.assertEqual(store.validate_review_payload(payload), [])
        self.assertEqual(set(load_fixture()), set(payload))
        fixture_file = load_fixture()["files"][0]
        self.assertEqual(set(fixture_file), set(payload["files"][0]))
        self.assertEqual(set(load_fixture()["draft"]), set(payload["draft"]))

    def test_frontend_draft_snapshot_is_accepted_and_submitted(self):
        self.start_app()
        draft = self.fixture_draft()
        self.assertEqual({c["side"] for c in draft["comments"]}, {"old", "new", "file"})
        status, body = self.api("PUT", "api/draft", draft)
        self.assertEqual((status, body.get("ok")), (200, True), body)
        status, payload = self.api("GET", "api/review")
        self.assertEqual(len(payload["draft"]["comments"]), len(draft["comments"]))
        status, body = self.api("POST", "api/submit", {"verdict": "request_changes", "score": 3,
                                                       "body": draft["body"]})
        self.assertEqual((status, body.get("ok")), (200, True), body)
        result = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(store.validate_result(result), [])
        by_id = {c["id"]: c for c in result["comments"]}
        self.assertEqual(set(by_id), {c["id"] for c in draft["comments"]})
        for c in draft["comments"]:
            got = by_id[c["id"]]
            with self.subTest(comment=c["id"]):
                self.assertEqual(got["side"], c["side"])
                self.assertEqual(got["body"], c["body"])
                if c["side"] == "file":
                    self.assertEqual(got["excerpt"], [])
                    self.assertEqual((got["line"], got["start_line"]), (None, None))
                else:
                    self.assertTrue(got["excerpt"], "inline comment has no excerpt")
                    key = "new" if c["side"] == "new" else "old"
                    self.assertIn(c["line"], [e[key] for e in got["excerpt"]])
                    for e in got["excerpt"]:
                        self.assertEqual(set(e), {"type", "old", "new", "text"})
        range_comment = by_id["c3"]
        self.assertEqual((range_comment["start_line"], range_comment["line"]), (94, 95))
        self.assertTrue({94, 95} <= {e["new"] for e in range_comment["excerpt"]})
        self.assertIn("```suggestion", range_comment["body"])

    def test_unknown_side_is_rejected(self):
        self.start_app()
        draft = self.fixture_draft()
        draft["comments"][0]["side"] = "sideways"
        status, body = self.api("PUT", "api/draft", draft)
        self.assertTrue(400 <= status < 500, (status, body))

    def test_unknown_file_id_is_rejected(self):
        self.start_app()
        draft = self.fixture_draft()
        draft["comments"][0]["file_id"] = "0000000000000000"
        status, body = self.api("PUT", "api/draft", draft)
        self.assertEqual(status, 422, body)

    def test_submit_after_submit_is_conflict(self):
        self.start_app()
        self.api("PUT", "api/draft", self.fixture_draft())
        status, _ = self.api("POST", "api/submit", {"verdict": "approve", "score": 5, "body": ""})
        self.assertEqual(status, 200)
        status, _ = self.api("PUT", "api/draft", self.fixture_draft())
        self.assertEqual(status, 409)


class LiveRunTest(ContractCase):
    def setUp(self):
        super().setUp()
        self.lines = []
        self.reader = None

    def test_live_run_with_real_cli(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(SCRUB_PREFIXES)}
        env["PATH"] = str(Path(__file__).resolve().parent / "fakes") + os.pathsep + env.get("PATH", "")
        proc = subprocess.Popen(
            [sys.executable, str(CLI), "review", "serve", "--repo", str(self.demo), "--repo", str(self.cost),
             "--out", str(self.out), "--no-open", "--expose", "off"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, stdin=subprocess.DEVNULL)
        self.addCleanup(self.reap, proc)
        ready = threading.Event()

        def pump():
            for line in proc.stdout:
                self.lines.append(line.rstrip("\n"))
                if line.startswith("url: "):
                    ready.set()

        self.reader = threading.Thread(target=pump, daemon=True)
        self.reader.start()
        self.assertTrue(ready.wait(DEADLINE), f"server did not print a url: {self.lines}")
        self.assertEqual(self.lines[0], "review: ready")
        url = next(l for l in self.lines if l.startswith("url: "))[5:]
        self.assertRegex(url, r"^http://127\.0\.0\.1:\d+/herdr-review/[\w-]+/$")
        host, _, rest = url[len("http://"):].partition("/")
        port = int(host.split(":")[1])
        base = "/" + rest

        def call(method, sub, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=DEADLINE)
            try:
                hdrs = {}
                if body is not None:
                    body = json.dumps(body).encode()
                    hdrs["Content-Type"] = "application/json"
                conn.request(method, base + sub, body=body, headers=hdrs)
                resp = conn.getresponse()
                data = resp.read()
                return resp.status, json.loads(data or b"null")
            finally:
                conn.close()

        status, payload = call("GET", "api/review")
        self.assertEqual(status, 200)
        self.assertEqual(store.validate_review_payload(payload), [])
        ids = {(f["repo"], f["path"]): f["id"] for f in payload["files"]}
        stamp = "2026-12-05T10:00:00.000Z"

        def comment(cid, repo, path, side, line, start, text):
            return {"id": cid, "file_id": ids[(repo, path)], "repo": repo, "path": path, "side": side,
                    "line": line, "start_line": start, "body": text, "created_at": stamp, "updated_at": stamp}

        draft = {
            "verdict": None, "score": None, "body": "", "viewed": [],
            "comments": [
                comment("a", "review-demo", "src/server.py", "new", 9, 9, "Where is TOKEN_BYTES read?"),
                comment("b", "review-demo", "src/server.py", "new", 95, 94,
                        "Merge these:\n\n```suggestion\nsend(length, cache)\n```"),
                comment("c", "review-demo", "src/markdown.js", "file", None, None, "Add a unit test."),
            ],
        }
        status, body = call("PUT", "api/draft", draft)
        self.assertEqual((status, body.get("ok")), (200, True), body)
        status, body = call("POST", "api/submit", {"verdict": "request_changes", "score": 3, "body": "Please fix."})
        self.assertEqual((status, body.get("ok")), (200, True), body)
        self.assertEqual(body["result_file"], str(self.out))

        try:
            code = proc.wait(timeout=DEADLINE)
        except subprocess.TimeoutExpired:
            self.fail(f"server did not exit after submit: {self.lines}")
        self.reader.join(DEADLINE)
        self.assertEqual(code, 0, self.lines)
        self.assertEqual(self.lines[-1], f"review: submitted {self.out}")

        result = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(store.validate_result(result), [])
        self.assertEqual((result["schema"], result["verdict"], result["score"], result["body"]),
                         (1, "request_changes", 3, "Please fix."))
        by_id = {c["id"]: c for c in result["comments"]}
        self.assertEqual(set(by_id), {"a", "b", "c"})
        self.assertIn(9, [e["new"] for e in by_id["a"]["excerpt"]])
        self.assertTrue({94, 95} <= {e["new"] for e in by_id["b"]["excerpt"]})
        self.assertEqual(by_id["c"]["excerpt"], [])
        self.assertIn("```suggestion", by_id["b"]["body"])
        print("\nLIVE RUN stdout:\n" + "\n".join(self.lines) + f"\nexit code: {code}\nresult: {self.out}\n"
              + json.dumps(result, indent=1)[:1500])

    def reap(self, proc):
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=DEADLINE)
        except subprocess.TimeoutExpired:
            pass
        if proc.stdout:
            proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
