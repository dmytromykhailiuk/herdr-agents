import hashlib
import os
import re
import subprocess

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
MAX_CHANGED_LINES = 3000
MAX_UNTRACKED_BYTES = 1024 * 1024
BINARY_SNIFF = 8192
GIT_TIMEOUT = 60
SYMLINK_MODE = "120000"

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
DIFF_FLAGS = ("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/",
              "-M", "-U3", "--ignore-submodules")

LANGUAGES = {
    "py": "python", "pyi": "python", "js": "javascript", "mjs": "javascript", "cjs": "javascript",
    "jsx": "javascript", "ts": "typescript", "tsx": "typescript", "mts": "typescript", "cts": "typescript",
    "json": "json", "jsonc": "json", "md": "markdown", "markdown": "markdown", "sh": "bash", "bash": "bash",
    "zsh": "bash", "yml": "yaml", "yaml": "yaml", "toml": "ini", "ini": "ini", "cfg": "ini", "conf": "ini",
    "html": "xml", "htm": "xml", "xml": "xml", "svg": "xml", "vue": "xml", "css": "css", "scss": "scss",
    "less": "less", "go": "go", "rs": "rust", "java": "java", "kt": "kotlin", "kts": "kotlin", "swift": "swift",
    "rb": "ruby", "php": "php", "c": "c", "h": "c", "cc": "cpp", "cpp": "cpp", "cxx": "cpp", "hpp": "cpp",
    "hh": "cpp", "m": "objectivec", "mm": "objectivec", "cs": "csharp", "sql": "sql", "lua": "lua",
    "pl": "perl", "pm": "perl", "r": "r", "dart": "dart", "scala": "scala", "graphql": "graphql",
    "gql": "graphql", "diff": "diff", "patch": "diff", "ps1": "powershell", "dockerfile": "dockerfile",
    "mk": "makefile", "txt": "plaintext",
}
NAMES = {"dockerfile": "dockerfile", "makefile": "makefile", "gnumakefile": "makefile", "rakefile": "ruby",
         "gemfile": "ruby", "cmakelists.txt": "cmake"}

C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


class GitError(Exception):
    pass


def git_env():
    env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_EXTERNAL_DIFF"):
        env.pop(key, None)
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_PAGER="cat", PAGER="cat", GIT_TERMINAL_PROMPT="0")
    return env


def run_git(cwd, *args, ok=(0,), binary=False):
    cmd = ["git", "-c", "core.quotePath=false", *args]
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=git_env(), capture_output=True, timeout=GIT_TIMEOUT,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise GitError(f"git {args[0]} failed: {e}") from None
    if proc.returncode not in ok:
        msg = proc.stderr.decode("utf-8", "replace").strip() or f"exit {proc.returncode}"
        raise GitError(f"git {' '.join(args[:2])} failed in {cwd}: {msg}")
    return proc.stdout if binary else proc.stdout.decode("utf-8", "replace")


def try_git(cwd, *args):
    try:
        return run_git(cwd, *args).strip()
    except GitError:
        return None


def toplevel(path):
    if not os.path.isdir(path):
        raise GitError(f"not a directory: {path}")
    top = try_git(path, "rev-parse", "--show-toplevel")
    if not top:
        raise GitError(f"not a git work tree: {path}")
    return os.path.realpath(top)


def default_branch(top):
    ref = try_git(top, "symbolic-ref", "-q", "refs/remotes/origin/HEAD")
    if ref and try_git(top, "rev-parse", "--verify", "-q", ref + "^{commit}"):
        return ref[len("refs/remotes/"):] if ref.startswith("refs/remotes/") else ref
    for name in ("main", "master"):
        if try_git(top, "rev-parse", "--verify", "-q", f"refs/heads/{name}^{{commit}}"):
            return name
    return None


def resolve_base(top, base=None):
    head = try_git(top, "rev-parse", "--verify", "-q", "HEAD^{commit}")
    if base:
        sha = try_git(top, "rev-parse", "--verify", "-q", f"{base}^{{commit}}")
        if not sha:
            raise GitError(f"unknown --base ref {base!r} in {top}")
        return base, sha
    if not head:
        return "(empty tree)", EMPTY_TREE
    branch = default_branch(top)
    if branch:
        mb = try_git(top, "merge-base", "HEAD", branch)
        if mb and mb != head:
            return branch, mb
    return "HEAD", head


def head_ref(top):
    name = try_git(top, "symbolic-ref", "-q", "--short", "HEAD")
    return name or "HEAD"


def file_id(top, path):
    return hashlib.sha1(f"{top}\0{path}".encode("utf-8")).hexdigest()[:16]


def language(path):
    base = os.path.basename(path).lower()
    if base in NAMES:
        return NAMES[base]
    if base.startswith("dockerfile"):
        return "dockerfile"
    _, ext = os.path.splitext(base)
    return LANGUAGES.get(ext[1:], "plaintext") if ext else "plaintext"


def unquote_c(s):
    if not s.startswith('"'):
        return s, ""
    out = bytearray()
    i = 1
    while i < len(s):
        ch = s[i]
        if ch == '"':
            return out.decode("utf-8", "replace"), s[i + 1:]
        if ch == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            if nxt in "01234567":
                j = i + 1
                while j < len(s) and j < i + 4 and s[j] in "01234567":
                    j += 1
                out.append(int(s[i + 1:j], 8) & 0xFF)
                i = j
                continue
            out.append(C_ESCAPES.get(nxt, ord(nxt) if ord(nxt) < 128 else 63))
            i += 2
            continue
        out.extend(ch.encode("utf-8"))
        i += 1
    return out.decode("utf-8", "replace"), ""


def header_path(value, prefix):
    value = value.rstrip("\t") if not value.startswith('"') else value
    if value == "/dev/null":
        return None
    path, _ = unquote_c(value)
    return path[len(prefix):] if path.startswith(prefix) else path


def git_line_paths(rest):
    if rest.startswith('"'):
        a, tail = unquote_c(rest)
        tail = tail.lstrip(" ")
        b, _ = unquote_c(tail) if tail.startswith('"') else (tail, "")
        return a[2:] if a.startswith("a/") else a, b[2:] if b.startswith("b/") else b
    if len(rest) >= 5 and (len(rest) - 5) % 2 == 0:
        n = (len(rest) - 5) // 2
        p = rest[2:2 + n]
        if rest == f"a/{p} b/{p}":
            return p, p
    if ' "' in rest:
        a, _, q = rest.partition(' "')
        b, _ = unquote_c('"' + q)
    elif " b/" in rest:
        a, _, b = rest.partition(" b/")
        b = "b/" + b
    else:
        return rest, rest
    return (a[2:] if a.startswith("a/") else a), (b[2:] if b.startswith("b/") else b)


class DiffFile:
    def __init__(self, repo, top, base_sha, path, old_path, status):
        self.repo = repo
        self.top = top
        self.base_sha = base_sha
        self.path = path
        self.old_path = old_path
        self.status = status
        self.id = file_id(top, path)
        self.additions = 0
        self.deletions = 0
        self.language = language(path)
        self.too_large = False
        self.binary = False
        self.untracked = False
        self.symlink_new = False
        self._hunks = []

    def hunks(self):
        if self._hunks is None:
            self._hunks = untracked_hunks(os.path.join(self.top, self.path))[0]
        return self._hunks

    def api(self):
        return {"id": self.id, "repo": self.repo, "path": self.path, "old_path": self.old_path,
                "status": self.status, "additions": self.additions, "deletions": self.deletions,
                "language": self.language, "too_large": self.too_large,
                "hunks": [] if self.too_large or self.binary else self.hunks()}

    def summary(self):
        return {"id": self.id, "repo": self.repo, "path": self.path, "status": self.status,
                "additions": self.additions, "deletions": self.deletions}


def _new_hunk(line, m):
    old_start, new_start = int(m.group(1)), int(m.group(3))
    old_lines = int(m.group(2)) if m.group(2) is not None else 1
    new_lines = int(m.group(4)) if m.group(4) is not None else 1
    return {"header": line, "old_start": old_start, "old_lines": old_lines, "new_start": new_start,
            "new_lines": new_lines, "lines": []}


def parse_patch(text):
    entries = []
    cur = None
    hunk = None
    rem_old = rem_new = 0
    o = n = 0
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        if hunk is not None and (rem_old > 0 or rem_new > 0):
            c = line[:1]
            if c == "+":
                hunk["lines"].append({"type": "add", "old": None, "new": n, "text": line[1:]})
                n += 1
                rem_new -= 1
                cur["additions"] += 1
            elif c == "-":
                hunk["lines"].append({"type": "del", "old": o, "new": None, "text": line[1:]})
                o += 1
                rem_old -= 1
                cur["deletions"] += 1
            elif c == "\\":
                hunk["lines"].append({"type": "meta", "old": None, "new": None, "text": line})
            else:
                hunk["lines"].append({"type": "context", "old": o, "new": n, "text": line[1:]})
                o += 1
                n += 1
                rem_old -= 1
                rem_new -= 1
            continue
        if line.startswith("\\") and hunk is not None:
            hunk["lines"].append({"type": "meta", "old": None, "new": None, "text": line})
            continue
        if line.startswith("diff --git "):
            a, b = git_line_paths(line[len("diff --git "):])
            cur = {"old": a, "new": b, "status": "modified", "binary": False, "mode": None, "hunks": [],
                   "additions": 0, "deletions": 0}
            entries.append(cur)
            hunk = None
            continue
        if cur is None:
            continue
        m = HUNK_RE.match(line)
        if m:
            hunk = _new_hunk(line, m)
            cur["hunks"].append(hunk)
            rem_old, rem_new = hunk["old_lines"], hunk["new_lines"]
            o, n = hunk["old_start"], hunk["new_start"]
            continue
        if hunk is not None:
            continue
        if line.startswith("new file mode "):
            cur["status"] = "added"
            cur["mode"] = line.split()[-1]
        elif line.startswith("deleted file mode "):
            cur["status"] = "deleted"
        elif line.startswith("new mode "):
            cur["mode"] = line.split()[-1]
        elif line.startswith("index "):
            parts = line.split()
            if len(parts) >= 3 and cur["mode"] is None:
                cur["mode"] = parts[2]
        elif line.startswith("rename from "):
            cur["old"] = header_path(line[len("rename from "):], "")
            cur["status"] = "renamed"
        elif line.startswith("rename to "):
            cur["new"] = header_path(line[len("rename to "):], "")
            cur["status"] = "renamed"
        elif line.startswith("--- "):
            p = header_path(line[4:], "a/")
            if p is not None:
                cur["old"] = p
        elif line.startswith("+++ "):
            p = header_path(line[4:], "b/")
            if p is not None:
                cur["new"] = p
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            cur["binary"] = True
    return entries


def sniff_binary(data):
    return b"\0" in data[:BINARY_SNIFF]


def untracked_hunks(full):
    if os.path.islink(full):
        data = os.readlink(full).encode("utf-8", "surrogateescape")
    else:
        with open(full, "rb") as f:
            data = f.read()
    if not data:
        return [], 0
    text = data.decode("utf-8", "replace")
    parts = text.split("\n")
    no_eol = parts[-1] != ""
    if not no_eol:
        parts.pop()
    lines = [{"type": "add", "old": None, "new": i + 1, "text": t} for i, t in enumerate(parts)]
    if no_eol:
        lines.append({"type": "meta", "old": None, "new": None, "text": "\\ No newline at end of file"})
    header = f"@@ -0,0 +1,{len(parts)} @@" if len(parts) != 1 else "@@ -0,0 +1 @@"
    return [{"header": header, "old_start": 0, "old_lines": 0, "new_start": 1, "new_lines": len(parts),
             "lines": lines}], len(parts)


def count_lines(full):
    count = 0
    last = b"\n"
    with open(full, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            count += chunk.count(b"\n")
            last = chunk[-1:]
    return count + (0 if last == b"\n" else 1)


def untracked_file(repo, top, base_sha, path):
    full = os.path.join(top, path)
    if not os.path.lexists(full) or (os.path.isdir(full) and not os.path.islink(full)):
        return None
    f = DiffFile(repo, top, base_sha, path, None, "added")
    f.untracked = True
    if os.path.islink(full):
        f.symlink_new = True
        f._hunks, f.additions = untracked_hunks(full)
        return f
    size = os.path.getsize(full)
    with open(full, "rb") as fh:
        head = fh.read(BINARY_SNIFF)
    if sniff_binary(head):
        f.binary = True
        f.status = "binary"
        return f
    if size > MAX_UNTRACKED_BYTES:
        f.too_large = True
        f.additions = count_lines(full)
        f._hunks = None
        return f
    f._hunks, f.additions = untracked_hunks(full)
    if f.additions > MAX_CHANGED_LINES:
        f.too_large = True
    return f


def repo_files(repo, top, base_sha):
    patch = run_git(top, *DIFF_FLAGS, base_sha, "--")
    files = []
    for e in parse_patch(patch):
        status = e["status"]
        path = e["old"] if status == "deleted" else e["new"]
        old_path = None if status == "added" else e["old"]
        f = DiffFile(repo, top, base_sha, path, old_path, status)
        f.additions, f.deletions = e["additions"], e["deletions"]
        f.symlink_new = e["mode"] == SYMLINK_MODE and status != "deleted"
        f._hunks = e["hunks"]
        if e["binary"]:
            f.binary = True
            f.status = "binary"
            f._hunks = []
        elif f.additions + f.deletions > MAX_CHANGED_LINES:
            f.too_large = True
        files.append(f)
    raw = run_git(top, "ls-files", "--others", "--exclude-standard", "-z", binary=True)
    for item in raw.split(b"\0"):
        if not item:
            continue
        path = item.decode("utf-8", "replace")
        if path.endswith("/"):
            continue
        f = untracked_file(repo, top, base_sha, path)
        if f is not None:
            files.append(f)
    files.sort(key=lambda x: x.path)
    return files


class Review:
    def __init__(self, repos, files):
        self.repos = repos
        self.files = files
        self.by_id = {f.id: f for f in files}

    def repos_api(self):
        return [{k: r[k] for k in ("name", "path", "base_ref", "base_sha", "head_ref")} for r in self.repos]


def collect(paths, base=None):
    repos = []
    files = []
    seen = set()
    names = set()
    for p in paths:
        top = toplevel(os.path.abspath(os.path.expanduser(p)))
        if top in seen:
            continue
        seen.add(top)
        name = os.path.basename(top) or top
        k = 2
        unique = name
        while unique in names:
            unique = f"{name}-{k}"
            k += 1
        names.add(unique)
        base_ref, base_sha = resolve_base(top, base)
        repos.append({"name": unique, "path": top, "base_ref": base_ref, "base_sha": base_sha,
                      "head_ref": head_ref(top)})
        files.extend(repo_files(unique, top, base_sha))
    return Review(repos, files)


def inside(top, full):
    real_top = os.path.realpath(top)
    real = os.path.realpath(full)
    return real == real_top or real.startswith(real_top + os.sep)


def side_text(f, side):
    if side == "old":
        if not f.old_path or f.status == "added" or f.untracked:
            return None
        data = run_git(f.top, "show", f"{f.base_sha}:{f.old_path}", binary=True)
        return None if sniff_binary(data) else data.decode("utf-8", "replace")
    if f.status == "deleted":
        return None
    full = os.path.join(f.top, f.path)
    if f.symlink_new or os.path.islink(full):
        return "\n".join(ln["text"] for h in f.hunks() for ln in h["lines"] if ln["type"] in ("add", "context"))
    if not inside(f.top, full) or not os.path.isfile(full):
        return None
    with open(full, "rb") as fh:
        data = fh.read()
    return None if sniff_binary(data) else data.decode("utf-8", "replace")


def split_lines(text):
    if text is None or text == "":
        return []
    parts = text.split("\n")
    if parts[-1] == "":
        parts.pop()
    return parts
