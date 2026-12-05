import json
import threading
from datetime import datetime, timezone

from .. import core

SCHEMA = 1
VERDICTS = ("approve", "comment", "request_changes")
SIDES = ("old", "new", "file")
STATUSES = ("added", "modified", "deleted", "renamed", "binary")
LINE_TYPES = ("context", "add", "del", "meta")
NEEDS_TEXT = ("comment", "request_changes")
CONTEXT_LINES = 3
MAX_COMMENTS = 2000
COMMENT_KEYS = ("id", "file_id", "repo", "path", "side", "line", "start_line", "body", "created_at", "updated_at")
DRAFT_MODE = 0o600
RESULT_MODE = 0o644


class Invalid(Exception):
    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


class Conflict(Exception):
    pass


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def side_paths(out):
    base = out[:-5] if out.endswith(".json") else out
    return base + ".draft.json", base + ".server.json"


def write_json(path, obj, mode):
    core.atomic_write(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n", mode)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _str(v):
    return isinstance(v, str)


def _opt_str(v):
    return v is None or isinstance(v, str)


def empty_draft():
    return {"verdict": None, "score": None, "body": "", "comments": [], "viewed": []}


def validate_comment(c, where="comment"):
    if not isinstance(c, dict):
        return [f"{where}: must be an object"]
    p = []
    for key in ("id", "file_id"):
        if not _str(c.get(key)) or not c.get(key):
            p.append(f"{where}.{key}: must be a non-empty string")
    if not _str(c.get("body")):
        p.append(f"{where}.body: must be a string")
    for key in ("repo", "path", "created_at", "updated_at"):
        if not _opt_str(c.get(key)):
            p.append(f"{where}.{key}: must be a string")
    side = c.get("side")
    if side not in SIDES:
        p.append(f"{where}.side: must be one of {', '.join(SIDES)}")
        return p
    line, start = c.get("line"), c.get("start_line")
    if side == "file":
        if line is not None or start is not None:
            p.append(f"{where}: line and start_line must be null for side 'file'")
        return p
    if not _int(line) or line < 1:
        p.append(f"{where}.line: must be a positive integer")
    if start is not None and (not _int(start) or start < 1):
        p.append(f"{where}.start_line: must be a positive integer or null")
    elif _int(start) and _int(line) and start > line:
        p.append(f"{where}: start_line must be <= line")
    return p


def validate_draft(d):
    if not isinstance(d, dict):
        return ["draft: must be an object"]
    p = []
    if d.get("verdict") is not None and d.get("verdict") not in VERDICTS:
        p.append(f"draft.verdict: must be null or one of {', '.join(VERDICTS)}")
    score = d.get("score")
    if score is not None and (not _int(score) or not 1 <= score <= 5):
        p.append("draft.score: must be null or an integer 1..5")
    if not _str(d.get("body", "")):
        p.append("draft.body: must be a string")
    comments = d.get("comments", [])
    if not isinstance(comments, list):
        p.append("draft.comments: must be a list")
    else:
        if len(comments) > MAX_COMMENTS:
            p.append(f"draft.comments: at most {MAX_COMMENTS} comments")
        ids = set()
        for i, c in enumerate(comments):
            p.extend(validate_comment(c, f"draft.comments[{i}]"))
            if isinstance(c, dict) and _str(c.get("id")):
                if c["id"] in ids:
                    p.append(f"draft.comments[{i}].id: duplicate id {c['id']!r}")
                ids.add(c["id"])
    viewed = d.get("viewed", [])
    if not isinstance(viewed, list) or not all(_str(v) for v in viewed):
        p.append("draft.viewed: must be a list of file ids")
    return p


def validate_line(ln, where):
    if not isinstance(ln, dict):
        return [f"{where}: must be an object"]
    p = []
    if ln.get("type") not in LINE_TYPES:
        p.append(f"{where}.type: must be one of {', '.join(LINE_TYPES)}")
    for key in ("old", "new"):
        if ln.get(key) is not None and not _int(ln.get(key)):
            p.append(f"{where}.{key}: must be an integer or null")
    if not _str(ln.get("text")):
        p.append(f"{where}.text: must be a string")
    return p


def validate_hunk(h, where):
    if not isinstance(h, dict):
        return [f"{where}: must be an object"]
    p = []
    if not _str(h.get("header")):
        p.append(f"{where}.header: must be a string")
    for key in ("old_start", "old_lines", "new_start", "new_lines"):
        if not _int(h.get(key)) or h.get(key) < 0:
            p.append(f"{where}.{key}: must be a non-negative integer")
    lines = h.get("lines")
    if not isinstance(lines, list):
        p.append(f"{where}.lines: must be a list")
    else:
        for i, ln in enumerate(lines):
            p.extend(validate_line(ln, f"{where}.lines[{i}]"))
    return p


def validate_file(f, where):
    if not isinstance(f, dict):
        return [f"{where}: must be an object"]
    p = []
    for key in ("id", "repo", "path", "language"):
        if not _str(f.get(key)) or not f.get(key):
            p.append(f"{where}.{key}: must be a non-empty string")
    if not _opt_str(f.get("old_path")):
        p.append(f"{where}.old_path: must be a string or null")
    if f.get("status") not in STATUSES:
        p.append(f"{where}.status: must be one of {', '.join(STATUSES)}")
    for key in ("additions", "deletions"):
        if not _int(f.get(key)) or f.get(key) < 0:
            p.append(f"{where}.{key}: must be a non-negative integer")
    if not isinstance(f.get("too_large"), bool):
        p.append(f"{where}.too_large: must be a boolean")
    hunks = f.get("hunks")
    if not isinstance(hunks, list):
        p.append(f"{where}.hunks: must be a list")
    else:
        for i, h in enumerate(hunks):
            p.extend(validate_hunk(h, f"{where}.hunks[{i}]"))
    return p


def _validate_repos(repos, keys, where="repos"):
    if not isinstance(repos, list) or not repos:
        return [f"{where}: must be a non-empty list"]
    p = []
    for i, r in enumerate(repos):
        if not isinstance(r, dict):
            p.append(f"{where}[{i}]: must be an object")
            continue
        for key in keys:
            if not _str(r.get(key)):
                p.append(f"{where}[{i}].{key}: must be a string")
    return p


def validate_review_payload(obj):
    if not isinstance(obj, dict):
        return ["review: must be an object"]
    p = []
    for key in ("title", "created_at"):
        if not _str(obj.get(key)):
            p.append(f"{key}: must be a string")
    if not isinstance(obj.get("submitted"), bool):
        p.append("submitted: must be a boolean")
    p.extend(_validate_repos(obj.get("repos"), ("name", "path", "base_ref", "base_sha", "head_ref")))
    files = obj.get("files")
    ids = set()
    if not isinstance(files, list):
        p.append("files: must be a list")
    else:
        for i, f in enumerate(files):
            p.extend(validate_file(f, f"files[{i}]"))
            if isinstance(f, dict) and _str(f.get("id")):
                if f["id"] in ids:
                    p.append(f"files[{i}].id: duplicate id {f['id']!r}")
                ids.add(f["id"])
    draft = obj.get("draft")
    p.extend(validate_draft(draft))
    if isinstance(draft, dict) and isinstance(draft.get("comments"), list) and ids:
        for i, c in enumerate(draft["comments"]):
            if isinstance(c, dict) and _str(c.get("file_id")) and c["file_id"] not in ids:
                p.append(f"draft.comments[{i}].file_id: unknown file id {c['file_id']!r}")
    return p


def validate_result(obj):
    if not isinstance(obj, dict):
        return ["result: must be an object"]
    p = []
    if obj.get("schema") != SCHEMA:
        p.append(f"schema: must be {SCHEMA}")
    for key in ("title", "submitted_at", "body"):
        if not _str(obj.get(key)):
            p.append(f"{key}: must be a string")
    if obj.get("verdict") not in VERDICTS:
        p.append(f"verdict: must be one of {', '.join(VERDICTS)}")
    score = obj.get("score")
    if not _int(score) or not 1 <= score <= 5:
        p.append("score: must be an integer 1..5")
    p.extend(_validate_repos(obj.get("repos"), ("name", "path", "base_ref", "base_sha")))
    files = obj.get("files")
    if not isinstance(files, list):
        p.append("files: must be a list")
    else:
        for i, f in enumerate(files):
            where = f"files[{i}]"
            if not isinstance(f, dict):
                p.append(f"{where}: must be an object")
                continue
            for key in ("id", "repo", "path"):
                if not _str(f.get(key)):
                    p.append(f"{where}.{key}: must be a string")
            if f.get("status") not in STATUSES:
                p.append(f"{where}.status: must be one of {', '.join(STATUSES)}")
            for key in ("additions", "deletions"):
                if not _int(f.get(key)):
                    p.append(f"{where}.{key}: must be an integer")
    comments = obj.get("comments")
    if not isinstance(comments, list):
        p.append("comments: must be a list")
    else:
        for i, c in enumerate(comments):
            where = f"comments[{i}]"
            p.extend(validate_comment(c, where))
            if not isinstance(c, dict):
                continue
            for key in ("repo", "path", "created_at", "updated_at"):
                if not _str(c.get(key)):
                    p.append(f"{where}.{key}: must be a string")
            excerpt = c.get("excerpt")
            if not isinstance(excerpt, list):
                p.append(f"{where}.excerpt: must be a list")
            else:
                for j, ln in enumerate(excerpt):
                    p.extend(validate_line(ln, f"{where}.excerpt[{j}]"))
    return p


def validate_submit(obj, draft):
    if not isinstance(obj, dict):
        return ["submit: must be an object"]
    p = []
    verdict = obj.get("verdict")
    if verdict not in VERDICTS:
        p.append(f"verdict: required, one of {', '.join(VERDICTS)}")
    score = obj.get("score")
    if not _int(score) or not 1 <= score <= 5:
        p.append("score: required, an integer 1..5")
    body = obj.get("body", "")
    if body is None:
        body = ""
    if not _str(body):
        p.append("body: must be a string")
    elif verdict in NEEDS_TEXT and not body.strip() and not (draft or {}).get("comments"):
        p.append(f"body: a {verdict} review needs a summary or at least one comment")
    return p


def _hunk_delta(hunks, side, k):
    delta = 0
    for h in hunks:
        start, count = (h["new_start"], h["new_lines"]) if side == "new" else (h["old_start"], h["old_lines"])
        if start + count - 1 < k:
            delta += h["new_lines"] - h["old_lines"]
    return delta


def build_excerpt(hunks, comment, read_lines=None):
    side = comment.get("side")
    if side not in ("old", "new") or not _int(comment.get("line")):
        return []
    end = comment["line"]
    start = comment.get("start_line") if _int(comment.get("start_line")) else end
    start, end = min(start, end), max(start, end)
    def hits(lo):
        return [(hi, i) for hi, h in enumerate(hunks or []) for i, ln in enumerate(h["lines"])
                if ln.get(side) is not None and lo <= ln[side] <= end]

    def row(ln):
        return {"type": ln["type"], "old": ln.get("old"), "new": ln.get("new"), "text": ln["text"]}

    text = None
    if read_lines is not None:
        try:
            text = read_lines(side)
        except Exception:
            text = None

    def file_rows(lo, hi):
        if not text:
            return []
        rows = []
        in_hunk = {ln[side]: ln for h in hunks or [] for ln in h["lines"] if ln.get(side) is not None}
        for k in range(max(1, lo), min(hi, len(text)) + 1):
            if k in in_hunk:
                ln = in_hunk[k]
                rows.append({"type": ln["type"], "old": ln.get("old"), "new": ln.get("new"), "text": text[k - 1]})
                continue
            d = _hunk_delta(hunks or [], side, k)
            old, new = (k - d, k) if side == "new" else (k, k + d)
            rows.append({"type": "context", "old": old, "new": new, "text": text[k - 1]})
        return rows

    anchored = hits(start)
    if anchored:
        (h0, i0), (h1, i1) = hits(start - CONTEXT_LINES)[0], anchored[-1]
        out = []
        for hi in range(h0, h1 + 1):
            lines = hunks[hi]["lines"]
            a = i0 if hi == h0 else 0
            b = i1 + 1 if hi == h1 else len(lines)
            chunk = lines[a:b]
            if out:
                prev = next((r[side] for r in reversed(out) if r.get(side) is not None), None)
                first = next((ln[side] for ln in chunk if ln.get(side) is not None), None)
                if prev is not None and first is not None:
                    out.extend(file_rows(prev + 1, first - 1))
            out.extend(row(ln) for ln in chunk)
        first = next((r[side] for r in out if r.get(side) is not None), None)
        if first is not None and first > start:
            out = file_rows(start - CONTEXT_LINES, first - 1) + out
        last = next((r[side] for r in reversed(out) if r.get(side) is not None), None)
        if last is not None and last < end:
            out.extend(file_rows(last + 1, end))
        return out
    return file_rows(start - CONTEXT_LINES, end)


class Store:
    def __init__(self, out, review, title, line_reader=None):
        self.out = out
        self.draft_path, self.server_path = side_paths(out)
        self.review = review
        self.title = title
        self.created_at = now_iso()
        self.line_reader = line_reader
        self.lock = threading.Lock()
        self.draft = empty_draft()
        self.updated_at = None
        self.submitted = False

    def _known(self, draft):
        p = []
        for i, c in enumerate(draft.get("comments") or []):
            if isinstance(c, dict) and _str(c.get("file_id")) and c["file_id"] not in self.review.by_id:
                p.append(f"draft.comments[{i}].file_id: unknown file id {c['file_id']!r}")
        for v in draft.get("viewed") or []:
            if _str(v) and v not in self.review.by_id:
                p.append(f"draft.viewed: unknown file id {v!r}")
        return p

    def _normalize(self, draft, stamp):
        comments = []
        for c in draft.get("comments") or []:
            f = self.review.by_id[c["file_id"]]
            n = {k: c.get(k) for k in COMMENT_KEYS}
            n["repo"] = f.repo
            n["path"] = f.path
            if n["side"] != "file" and n["start_line"] is None:
                n["start_line"] = n["line"]
            n["created_at"] = n["created_at"] or stamp
            n["updated_at"] = n["updated_at"] or stamp
            comments.append(n)
        return {"verdict": draft.get("verdict"), "score": draft.get("score"), "body": draft.get("body") or "",
                "comments": comments, "viewed": list(dict.fromkeys(draft.get("viewed") or []))}

    def restore(self):
        saved = read_json(self.draft_path)
        if not isinstance(saved, dict) or not isinstance(saved.get("draft"), dict):
            return None
        draft = saved["draft"]
        if validate_draft(draft):
            return None
        kept = [c for c in draft.get("comments") or [] if c["file_id"] in self.review.by_id]
        dropped = len(draft.get("comments") or []) - len(kept)
        draft = dict(draft, comments=kept, viewed=[v for v in draft.get("viewed") or [] if v in self.review.by_id])
        with self.lock:
            self.draft = self._normalize(draft, now_iso())
            self.updated_at = saved.get("updated_at") if _str(saved.get("updated_at")) else None
        return dropped

    def put_draft(self, obj):
        with self.lock:
            if self.submitted:
                raise Conflict("review already submitted")
            problems = validate_draft(obj)
            if not problems:
                problems = self._known(obj)
            if problems:
                raise Invalid(problems)
            stamp = now_iso()
            draft = self._normalize(obj, stamp)
            write_json(self.draft_path, {"schema": SCHEMA, "out": self.out, "updated_at": stamp, "draft": draft},
                       DRAFT_MODE)
            self.draft = draft
            self.updated_at = stamp
            return stamp

    def _reader(self, f):
        if self.line_reader is None:
            return None
        return lambda side: self.line_reader(f, side)

    def build_result(self, obj):
        comments = []
        for c in self.draft["comments"]:
            f = self.review.by_id.get(c["file_id"])
            excerpt = build_excerpt(f.hunks() if f else [], c, self._reader(f) if f else None)
            comments.append(dict(c, excerpt=excerpt))
        return {"schema": SCHEMA, "title": self.title, "submitted_at": now_iso(), "verdict": obj["verdict"],
                "score": obj["score"], "body": obj.get("body") or "",
                "repos": [{k: r[k] for k in ("name", "path", "base_ref", "base_sha")} for r in self.review.repos],
                "files": [f.summary() for f in self.review.files], "comments": comments}

    def submit(self, obj):
        with self.lock:
            if self.submitted:
                raise Conflict("review already submitted")
            problems = validate_submit(obj, self.draft)
            if problems:
                raise Invalid(problems)
            result = self.build_result(obj)
            problems = validate_result(result)
            if problems:
                raise Invalid(problems)
            write_json(self.out, result, RESULT_MODE)
            self.submitted = True
            return self.out

    def payload(self, files_api):
        with self.lock:
            return {"title": self.title, "created_at": self.created_at, "submitted": self.submitted,
                    "repos": self.review.repos_api(), "files": files_api,
                    "draft": json.loads(json.dumps(self.draft))}
