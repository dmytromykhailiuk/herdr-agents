import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import FAKES, LIB  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent.review import tailnet  # noqa: E402

FAKE = str(FAKES / "tailscale")
TOKEN = "tok123"
HERDR_UI = {"/": {"Proxy": "http://127.0.0.1:7317"}}


def dead_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TailnetTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="herdr-review-ts-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.log = self.dir / "log.jsonl"
        self.state = self.dir / "state.json"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("HERDR_", "FAKE_TAILSCALE"))}
        self.env.update(HERDR_REVIEW_TAILSCALE=FAKE, FAKE_TAILSCALE_LOG=str(self.log),
                        FAKE_TAILSCALE_STATE=str(self.state))
        self.extra = []

    def set_handlers(self, handlers):
        self.state.write_text(json.dumps({"TCP": {"443": {"HTTPS": True}},
                                          "Web": {"fake-mac.tail0000.ts.net:443": {"Handlers": handlers}}}))

    def handlers(self):
        try:
            data = json.loads(self.state.read_text())
        except FileNotFoundError:
            return {}
        return data.get("Web", {}).get("fake-mac.tail0000.ts.net:443", {}).get("Handlers", {})

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def bind_extra(self, ip):
        self.extra.append(ip)
        return 4242

    def expose(self, mode, **env):
        self.env.update(env)
        return tailnet.expose(mode, 1234, TOKEN, self.bind_extra, env=self.env)

    def assert_safe_calls(self):
        for argv in self.calls():
            self.assertNotIn("reset", argv)
            self.assertNotIn("--yes", argv)
            if argv and argv[0] == "serve" and argv[-1] == "off":
                self.assertIn("--set-path", argv)
                self.assertTrue(argv[argv.index("--set-path") + 1].startswith("/herdr-review/"), argv)

    def test_find_binary(self):
        self.assertEqual(tailnet.find_binary({"HERDR_REVIEW_TAILSCALE": FAKE}), FAKE)
        self.assertIsNone(tailnet.find_binary({"HERDR_REVIEW_TAILSCALE": ""}))
        self.assertIsNone(tailnet.find_binary({"HERDR_REVIEW_TAILSCALE": str(self.dir / "missing")}))
        self.assertEqual(tailnet.find_binary({"PATH": str(FAKES)}), FAKE)

    def test_tailscale_serve_bg_set_path_and_off(self):
        self.set_handlers(dict(HERDR_UI))
        exp = self.expose("tailscale-serve")
        self.assertEqual(exp.mode, "tailscale-serve")
        self.assertEqual(exp.urls, [f"https://fake-mac.tail0000.ts.net/herdr-review/{TOKEN}/"])
        self.assertEqual(exp.tailscale_path, f"/herdr-review/{TOKEN}")
        self.assertIn("fake-mac.tail0000.ts.net", exp.hosts)
        self.assertEqual(exp.warnings, [])
        self.assertIn(["serve", "--bg", "--https=443", "--set-path", f"/herdr-review/{TOKEN}",
                       f"http://127.0.0.1:1234/herdr-review/{TOKEN}"], self.calls())
        self.assertIn(f"/herdr-review/{TOKEN}", self.handlers())
        self.assertEqual(exp.teardown(), (True, ""))
        self.assertIn(["serve", "--https=443", "--set-path", f"/herdr-review/{TOKEN}", "off"], self.calls())
        self.assertEqual(self.handlers(), HERDR_UI)
        self.assertIsNone(exp.tailscale_path)
        self.assertEqual(exp.teardown(), (True, ""))
        self.assert_safe_calls()

    def test_auto_uses_tailscale_serve_when_running(self):
        exp = self.expose("auto")
        self.assertEqual(exp.mode, "tailscale-serve")
        exp.teardown()
        self.assert_safe_calls()

    def test_off_never_calls_tailscale(self):
        exp = self.expose("off")
        self.assertEqual((exp.mode, exp.urls, exp.warnings), ("off", [], []))
        self.assertEqual(self.calls(), [])

    def test_handler_does_not_exist_is_success(self):
        ts = tailnet.Tailscale(FAKE, env=self.env)
        self.assertEqual(ts.serve_off("/herdr-review/none"), (True, ""))
        self.assertEqual(self.calls()[-1], ["serve", "--https=443", "--set-path", "/herdr-review/none", "off"])

    def test_off_retries_when_serve_config_busy(self):
        self.set_handlers({f"/herdr-review/{TOKEN}": {"Proxy": "http://127.0.0.1:1/herdr-review/x"}})
        self.env["FAKE_TAILSCALE_OFF_BUSY"] = "2"
        ts = tailnet.Tailscale(FAKE, env=self.env, sleep=lambda s: None)
        self.assertEqual(ts.serve_off(f"/herdr-review/{TOKEN}"), (True, ""))
        self.assertEqual(len([c for c in self.calls() if c[-1] == "off"]), 3)
        self.assertEqual(self.handlers(), {})

    def test_off_gives_up_after_three_busy_attempts(self):
        self.env["FAKE_TAILSCALE_OFF_BUSY"] = "5"
        ts = tailnet.Tailscale(FAKE, env=self.env, sleep=lambda s: None)
        ok, msg = ts.serve_off(f"/herdr-review/{TOKEN}")
        self.assertFalse(ok)
        self.assertIn("Another client", msg)
        self.assertEqual(len(self.calls()), 3)

    def test_serve_failure_falls_back_to_tailnet_ip(self):
        exp = self.expose("tailscale-serve", FAKE_TAILSCALE_SERVE_FAIL="boom", FAKE_TAILSCALE_IP="127.0.0.1")
        self.assertEqual(exp.mode, "tailnet-ip")
        self.assertEqual(self.extra, ["127.0.0.1"])
        self.assertEqual(exp.urls, [f"http://127.0.0.1:4242/herdr-review/{TOKEN}/"])
        self.assertIsNone(exp.tailscale_path)
        self.assertEqual(len(exp.warnings), 1)
        self.assertIn("tailscale serve failed (boom)", exp.warnings[0])
        self.assertIn("falling back to tailnet-ip", exp.warnings[0])
        self.assert_safe_calls()

    def test_serve_ok_but_handler_missing_falls_back_to_tailnet_ip(self):
        exp = self.expose("tailscale-serve", FAKE_TAILSCALE_SERVE_NOOP="1", FAKE_TAILSCALE_IP="127.0.0.1")
        self.assertEqual(exp.mode, "tailnet-ip")
        self.assertIsNone(exp.tailscale_path)
        self.assertEqual(len(exp.warnings), 1)
        self.assertIn("falling back to tailnet-ip", exp.warnings[0])
        self.assertEqual(self.handlers(), {})
        self.assert_safe_calls()

    def test_tailnet_ip_mode_and_bind_failure(self):
        exp = self.expose("tailnet-ip", FAKE_TAILSCALE_IP="100.64.0.9")
        self.assertEqual((exp.mode, exp.urls), ("tailnet-ip", [f"http://100.64.0.9:4242/herdr-review/{TOKEN}/"]))
        self.assertIn("100.64.0.9", exp.hosts)
        self.assertFalse([c for c in self.calls() if c and c[0] == "serve"])

        def refuse(ip):
            raise OSError("cannot assign requested address")

        exp = tailnet.expose("tailnet-ip", 1234, TOKEN, refuse, env=self.env)
        self.assertEqual((exp.mode, exp.urls), ("off", []))
        self.assertIn("page is reachable on this Mac only", exp.warnings[0])

    def test_auto_without_tailscale(self):
        exp = self.expose("auto", HERDR_REVIEW_TAILSCALE="")
        self.assertEqual((exp.mode, exp.urls, exp.warnings), ("off", [], [tailnet.NOT_AVAILABLE]))
        self.assertEqual(self.calls(), [])

    def test_auto_with_stopped_backend(self):
        status = json.dumps({"BackendState": "Stopped", "Self": {"DNSName": "x.ts.net."}})
        exp = self.expose("auto", FAKE_TAILSCALE_STATUS_JSON=status)
        self.assertEqual((exp.mode, exp.warnings), ("off", [tailnet.NOT_AVAILABLE]))
        self.assertFalse([c for c in self.calls() if c and c[0] == "serve"])

    def test_stale_handlers_with_dead_ports_are_removed(self):
        live = socket.socket()
        live.bind(("127.0.0.1", 0))
        live.listen(1)
        self.addCleanup(live.close)
        live_port = live.getsockname()[1]
        stale = {"/herdr-review/old": {"Proxy": f"http://127.0.0.1:{dead_port()}/herdr-review/old"},
                 "/herdr-review/live": {"Proxy": f"http://127.0.0.1:{live_port}/herdr-review/live"}}
        self.set_handlers(dict(HERDR_UI, **stale))
        exp = self.expose("tailscale-serve")
        handlers = self.handlers()
        self.assertNotIn("/herdr-review/old", handlers)
        self.assertIn("/herdr-review/live", handlers)
        self.assertIn("/", handlers)
        self.assertIn(["serve", "--https=443", "--set-path", "/herdr-review/old", "off"], self.calls())
        exp.teardown()
        self.assertEqual(set(self.handlers()), {"/", "/herdr-review/live"})
        self.assert_safe_calls()

    def test_stale_handler_on_other_https_port_is_removed_with_that_port(self):
        host = "fake-mac.tail0000.ts.net"
        stale = {"/herdr-review/x": {"Proxy": f"http://127.0.0.1:{dead_port()}/herdr-review/x"},
                 "/other": {"Proxy": f"http://127.0.0.1:{dead_port()}"}}
        self.state.write_text(json.dumps({
            "TCP": {"443": {"HTTPS": True}, "8443": {"HTTPS": True}},
            "Web": {f"{host}:443": {"Handlers": HERDR_UI}, f"{host}:8443": {"Handlers": stale}}}))
        ts = tailnet.Tailscale(FAKE, env=self.env)
        self.assertEqual(ts.cleanup_stale(), ["/herdr-review/x"])
        web = json.loads(self.state.read_text())["Web"]
        self.assertEqual(web[f"{host}:443"]["Handlers"], HERDR_UI)
        self.assertEqual(set(web[f"{host}:8443"]["Handlers"]), {"/other"})
        self.assertIn(["serve", "--https=8443", "--set-path", "/herdr-review/x", "off"], self.calls())
        self.assertNotIn(["serve", "--https=443", "--set-path", "/herdr-review/x", "off"], self.calls())
        self.assert_safe_calls()

    def test_remove_mapping_only_touches_review_paths(self):
        self.set_handlers(dict(HERDR_UI, **{"/herdr-review/abc": {"Proxy": "http://127.0.0.1:1/herdr-review/abc"}}))
        self.assertEqual(tailnet.remove_mapping("/", env=self.env), (True, ""))
        self.assertEqual(tailnet.remove_mapping(None, env=self.env), (True, ""))
        self.assertEqual(self.calls(), [])
        self.assertEqual(tailnet.remove_mapping("/herdr-review/abc", env=self.env), (True, ""))
        self.assertEqual(self.handlers(), HERDR_UI)
        self.assertEqual(tailnet.remove_mapping("/herdr-review/abc", env=dict(self.env, HERDR_REVIEW_TAILSCALE=""))[0],
                         False)

    def test_resolve_mode(self):
        self.assertEqual(tailnet.resolve_mode(None, {}), "auto")
        self.assertEqual(tailnet.resolve_mode(None, {"HERDR_REVIEW_EXPOSE": "tailnet-ip"}), "tailnet-ip")
        self.assertEqual(tailnet.resolve_mode("off", {"HERDR_REVIEW_EXPOSE": "tailnet-ip"}), "off")
        self.assertIsNone(tailnet.resolve_mode(None, {"HERDR_REVIEW_EXPOSE": "bogus"}))


if __name__ == "__main__":
    unittest.main()
