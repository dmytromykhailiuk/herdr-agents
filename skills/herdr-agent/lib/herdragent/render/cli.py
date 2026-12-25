import argparse
import os

from .. import core
from . import twins


def build_parser():
    parser = argparse.ArgumentParser(
        prog="herdr-agent render", allow_abbrev=False,
        description="Write an HTML page next to a Markdown report (plan.md -> plan.html) and print its absolute "
                    "path. A named file is always rendered; for a directory only its reports whose page is "
                    "missing or outdated are. An .html file made by something else is never overwritten.",
        epilog="Exit codes: 0 done, 1 a named file could not be rendered, 2 usage.")
    parser.add_argument("--title", help="page title instead of the first heading (one file only)")
    parser.add_argument("--project", help="project name shown on the page (one file only)")
    parser.add_argument("paths", nargs="+", metavar="file.md|dir")
    return parser


def render_named(path, title, project):
    if not path.lower().endswith(".md"):
        core.log(f"no HTML page for {path}: not a .md file")
        return None
    if not os.path.isfile(path):
        core.log(f"no HTML page for {path}: no such file")
        return None
    try:
        return twins.render_file(path, title=title, project=project)
    except Exception as e:
        core.log(f"no HTML page for {path}: {e!r}")
        return None


def main(argv):
    parser = build_parser()
    args = parser.parse_args(argv[1:])
    single = len(args.paths) == 1 and not os.path.isdir(args.paths[0])
    if (args.title is not None or args.project is not None) and not single:
        parser.error("--title and --project need exactly one file")
    code = core.EXIT_OK
    for path in args.paths:
        if os.path.isdir(path):
            created = twins.render_missing(path)
        else:
            twin = render_named(path, args.title, args.project)
            created = [twin] if twin else []
            if not twin:
                code = core.EXIT_ERR
        for twin in created:
            print(twin, flush=True)
    return code
