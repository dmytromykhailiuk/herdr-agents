"""herdr-agent review: a GitHub "Files changed" style review page for the working-tree diff.

serve   serve the page until the user submits; prints `review: ready`, `url: ...` lines, `warning: ...` lines
url     wait for a running server and print its `url:` and `warning:` lines
stop    stop the server (SIGTERM) or, when it is already gone, remove its tailscale mapping

Exit codes (serve): 0 submitted (`review: submitted <out>`), 2 usage, 3 git error or empty diff
(`review: empty diff`), 4 stopped (`review: stopped stop|signal|idle-timeout`).
Exit codes (url): 0 urls printed, 4 server finished or timed out.
"""
import argparse
import os
import signal
import time

from . import server, store, tailnet

DEFAULT_WAIT = 20.0
DEAD_GRACE = 2.0
STOP_WAIT = 10.0
EXIT_OK, EXIT_ERR, EXIT_USAGE, EXIT_NOT_RUNNING = 0, 1, 2, 4


def out_path(ap, value):
    path = os.path.abspath(os.path.expanduser(value))
    if not path.endswith(".json"):
        ap.error(f"--out must be a .json file (got {value})")
    return path


def build_parser():
    ap = argparse.ArgumentParser(prog="herdr-agent review", description=__doc__, allow_abbrev=False,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="sub", required=True, metavar="{serve,url,stop}")

    p = sub.add_parser("serve", allow_abbrev=False, help="serve the review page until Submit",
                       description="Serve the review page for the working-tree diff (staged, unstaged and "
                                   "untracked) against the base, block until Submit.")
    p.add_argument("--repo", action="append", required=True, metavar="ABS_PATH",
                   help="git repo to review (repeatable)")
    p.add_argument("--base", metavar="REF",
                   help="base ref (default: merge-base of HEAD and origin/HEAD, main or master)")
    p.add_argument("--out", required=True, metavar="ABS_PATH",
                   help="result file <dir>/review-<n>.json; .draft.json and .server.json go next to it")
    p.add_argument("--title", help="page title (default: Review: <repo names>)")
    p.add_argument("--expose", choices=tailnet.EXPOSE_MODES,
                   help="phone access: auto (tailscale-serve when tailscale runs), tailscale-serve, tailnet-ip, "
                        "off (default: $HERDR_REVIEW_EXPOSE or auto)")
    p.add_argument("--port", type=int, default=0, help="local port on 127.0.0.1 (default 0: any free port)")
    p.add_argument("--no-open", action="store_true", help="do not open the local URL in a browser")
    p.add_argument("--idle-timeout", type=float, metavar="S",
                   help="stop after S seconds without requests (default: $HERDR_REVIEW_IDLE_TIMEOUT or 86400)")
    p.set_defaults(fn=cmd_serve, parser=p)

    p = sub.add_parser("url", allow_abbrev=False, help="print the URLs of a running server",
                       description="Wait until the server for --out is ready and print its url: and warning: lines.")
    p.add_argument("--out", required=True, metavar="ABS_PATH", help="the --out of `review serve`")
    p.add_argument("--wait", type=float, default=DEFAULT_WAIT, metavar="S",
                   help=f"seconds to wait for the server (default {DEFAULT_WAIT:g})")
    p.set_defaults(fn=cmd_url, parser=p)

    p = sub.add_parser("stop", allow_abbrev=False, help="stop the server",
                       description="Send SIGTERM to the server for --out; if it is already gone, remove its "
                                   "tailscale serve mapping.")
    p.add_argument("--out", required=True, metavar="ABS_PATH", help="the --out of `review serve`")
    p.set_defaults(fn=cmd_stop, parser=p)
    return ap


def idle_timeout(ap, flag):
    if flag is not None:
        return flag
    value = os.environ.get("HERDR_REVIEW_IDLE_TIMEOUT", "").strip()
    if not value:
        return server.DEFAULT_IDLE_TIMEOUT
    try:
        return float(value)
    except ValueError:
        ap.error(f"HERDR_REVIEW_IDLE_TIMEOUT must be a number of seconds (got {value!r})")


def cmd_serve(ap, args):
    out = out_path(ap, args.out)
    repos = []
    for r in args.repo:
        path = os.path.abspath(os.path.expanduser(r))
        if not os.path.isdir(path):
            ap.error(f"--repo {r} is not a directory")
        repos.append(path)
    mode = tailnet.resolve_mode(args.expose)
    if mode is None:
        ap.error(f"HERDR_REVIEW_EXPOSE must be one of {', '.join(tailnet.EXPOSE_MODES)}")
    if not 0 <= args.port <= 65535:
        ap.error("--port must be 0..65535")
    timeout = idle_timeout(ap, args.idle_timeout)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    return server.run(repos, out, base=args.base, title=args.title, expose=mode, port=args.port,
                      no_open=args.no_open, idle_timeout=timeout)


def _live(rec):
    return isinstance(rec, dict) and not rec.get("exited") and server.review_process_alive(rec.get("pid"))


def cmd_url(ap, args):
    _, server_path = store.side_paths(out_path(ap, args.out))
    deadline = time.monotonic() + max(0.0, args.wait)
    dead_since = None
    while True:
        rec = store.read_json(server_path)
        now = time.monotonic()
        if _live(rec) and rec.get("urls"):
            for u in rec["urls"]:
                server.emit(f"url: {u}")
            for w in rec.get("warnings") or []:
                server.emit(f"warning: {w}")
            return EXIT_OK
        if isinstance(rec, dict) and not _live(rec):
            dead_since = now if dead_since is None else dead_since
            if now - dead_since >= DEAD_GRACE:
                server.emit(f"review: not running ({rec.get('exited') or 'process is gone'})")
                return EXIT_NOT_RUNNING
        else:
            dead_since = None
        if now >= deadline:
            server.emit("review: not running (timed out waiting for the server)")
            return EXIT_NOT_RUNNING
        time.sleep(0.1)


def cmd_stop(ap, args):
    _, server_path = store.side_paths(out_path(ap, args.out))
    rec = store.read_json(server_path)
    if not isinstance(rec, dict):
        server.emit("review: not running")
        return EXIT_OK
    pid = rec.get("pid")
    if _live(rec):
        store.write_json(server_path, dict(rec, stop_requested=True), store.DRAFT_MODE)
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as e:
            server.emit(f"review: error cannot signal pid {pid}: {e}")
            return EXIT_ERR
        deadline = time.monotonic() + STOP_WAIT
        while time.monotonic() < deadline:
            cur = store.read_json(server_path)
            if not _live(cur):
                break
            time.sleep(0.1)
        server.emit(f"review: stop sent to pid {pid}")
        return EXIT_OK
    path = rec.get("tailscale_path")
    if not path:
        server.emit("review: not running")
        return EXIT_OK
    ok, msg = tailnet.remove_mapping(path)
    if not ok:
        server.emit(f"warning: could not remove the tailscale mapping ({msg}); run: "
                    f"tailscale serve --https=443 --set-path {path} off")
        return EXIT_ERR
    store.write_json(server_path, dict(rec, tailscale_path=None, exited=rec.get("exited") or "killed"),
                     store.DRAFT_MODE)
    server.emit(f"review: not running; removed tailscale mapping {path}")
    return EXIT_OK


def main(argv):
    argv = list(argv)
    if argv and argv[0] == "review":
        argv = argv[1:]
    args = build_parser().parse_args(argv)
    return args.fn(args.parser, args)
