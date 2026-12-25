import os
import re
import shutil

from .. import core, policy

GUIDANCE = ("Orchestrators may run only read-only commands, git read subcommands, test runners and the herdr-agent, "
            "agent-report and vault CLIs; redirects may target only the artifacts directory, a temp dir or /dev/null. "
            "Delegate file changes to a writer agent.")

SUBST = "command substitution `$(` is not allowed; run the inner command separately"
BACKTICK = "command substitution with backticks is not allowed; run the inner command separately"

OPERATORS = ("&>>", ";;&", "<<<", "<<-", "&&", "||", "|&", ";;", ";&", ">>", ">|", ">&", "<<", "<>", "<&", "&>",
             "<(", ">(", ";", "&", "|", "<", ">", "(", ")")
SEPARATORS = frozenset((";", "&", "&&", "|", "||", "|&", "(", ")", "\n"))
REDIRECT_RE = re.compile(r"([0-9]*)(<<<|<<-|<<|<>|<&|<|>>|>\||>&|>|&>>|&>)")
INPUT_OPS = frozenset(("<", "<<", "<<-", "<<<", "<&"))
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ASSIGN_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(\+?)=")
VAR_TOKEN_RE = re.compile(r"\$(?:\{[^}]*\}|[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-])")
PARAM_ASSIGN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*:?=")
ZSH_MODIFIER_RE = re.compile(r":[A-Za-z&]")
GLOB_RE = re.compile(r"[*?\[]")
TARGET_UNSAFE_RE = re.compile(r"[{*?\[]")
BRACE_RE = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")
ARITH_ASSIGN_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:<<|>>|[-+*/%&|^])?=(?!=)")
DEV_FD_RE = re.compile(r"/dev/fd/[0-9]+")
FD_DUP_RE = re.compile(r"[0-9]+-?|-")
INT_RE = re.compile(r"[+-]?[0-9]+")
SUBSCRIPT_RE = re.compile(r"-?[0-9]+|@|\*")
PARAM_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*#?$!-]")
VAR_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[(?:-?[0-9]+|@|\*)\])?")
INDIRECT_OK_RE = re.compile(r"![A-Za-z_][A-Za-z0-9_]*(?:\[[@*]\]|[@*])")
PARAM_OPS = "-=+?#%/^,"
PARAM_TRANSFORMS = frozenset("QEAaKkUuL")
ARITH_OPS = frozenset(("-eq", "-ne", "-lt", "-le", "-gt", "-ge"))
DBL_OPS = frozenset(("&&", "||", "(", ")", "<", ">", "\n"))
INTEGER_TOKENS = frozenset(("$#", "$?", "$$", "$!"))
READ_VALUE_FLAGS = frozenset("adinNptu")
ARITH_HINT = ("bash evaluates it as arithmetic, where an array subscript like `a[$(cmd)]` runs a command; "
              "use plain integers or delegate the work")

DYNAMIC = object()
MISSING = object()

PROTECTED_NAMES = frozenset((
    "PATH", "PAGER", "EDITOR", "VISUAL", "LESSOPEN", "BASH_ENV", "ENV", "IFS", "PS4", "PROMPT_COMMAND",
    "NODE_OPTIONS", "PYTHONSTARTUP", "PYTHONHOME", "PYTHONUSERBASE", "HOME", "SHELL", "MANPAGER", "BASHOPTS",
    "SHELLOPTS", "MFLAGS", "GNUMAKEFLAGS", "CDPATH", "GLOBIGNORE"))
PROTECTED_PREFIXES = ("HERDR_", "CLAUDE_", "GIT_", "LD_", "DYLD_", "XDG_", "LESS", "PYTEST_", "GO", "CARGO_", "RUST",
                      "MAKE", "YARN_", "BUN_", "PNPM_")

KEYWORDS = frozenset(("if", "then", "else", "elif", "do", "while", "until", "!", "{"))
OPENERS = frozenset(("if", "while", "until", "{"))
CLOSERS = frozenset(("done", "fi", "}"))
DENIED_COMMANDS = {
    "case": "`case` statements are not allowed",
    "eval": "`eval` runs arbitrary code",
    "exec": "`exec` replaces the shell",
    "source": "`source` runs a script",
    ".": "`.` runs a script",
    "nohup": "`nohup` is not allowed",
    "sudo": "`sudo` is not allowed",
    "unset": "`unset` is not allowed",
    "declare": "`declare` is not allowed",
    "typeset": "`typeset` is not allowed",
    "function": "function definitions are not allowed",
    "let": f"`let` is not allowed: {ARITH_HINT}",
}
SHELLS = frozenset(("bash", "sh", "zsh", "dash"))
READ_ONLY = frozenset((
    "ls", "cat", "head", "tail", "grep", "egrep", "fgrep", "wc", "stat", "du", "df", "diff", "cmp", "comm", "jq",
    "cut", "tr", "nl", "column", "fold", "paste", "rev", "tac", "md5", "md5sum", "shasum", "sha256sum", "strings",
    "od", "hexdump", "which", "whereis", "basename", "dirname", "realpath", "readlink", "pwd", "date", "whoami", "id",
    "uname", "hostname", "printenv", "sleep", "seq", "ps", "pgrep", "lsof"))
PLAIN = READ_ONLY | frozenset(("echo", "true", "false", ":", "shift", "exit", "return", "break", "continue",
                               "type"))
XARGS_PLAIN = READ_ONLY | frozenset(("echo", "printf", "test", "[", "true", "false"))
SET_OPTIONS = frozenset(("errexit", "nounset", "xtrace", "pipefail", "verbose", "noclobber", "noglob", "allexport",
                         "errtrace", "functrace", "hashall", "noexec", "notify", "monitor", "braceexpand",
                         "histexpand", "physical"))
SET_FLAGS_RE = re.compile(r"[-+][abefhmnuvxBCEHPT]*(o?)")

GIT_READ = frozenset((
    "status", "diff", "log", "show", "blame", "annotate", "ls-files", "ls-tree", "ls-remote", "rev-parse", "rev-list",
    "describe", "shortlog", "cat-file", "merge-base", "name-rev", "grep", "for-each-ref", "show-ref",
    "count-objects", "check-ignore", "check-attr", "var", "version", "help"))
GIT_HELPER_RE = re.compile(r"[A-Za-z0-9+.-]+::")
GIT_SCHEME_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://")
GIT_DENIED_LONG = ("--output", "--ext-diff", "--upload-pack", "--open-files-in-pager")
GIT_BRANCH_FLAGS = frozenset(("--list", "--all", "--remotes", "--show-current", "--color", "--no-color"))
GIT_BRANCH_VALUE = frozenset(("--contains", "--merged", "--no-merged", "--sort", "--format", "--points-at"))
GIT_TAG_VALUE = frozenset(("--contains", "--sort", "--format"))
GIT_CONFIG_GET = frozenset(("--get", "--get-all", "--get-regexp", "--list", "-l"))
GIT_CONFIG_WRITE = ("--add", "--unset", "--replace-all", "--edit", "-e", "--rename-section", "--remove-section")

FIND_DENIED = frozenset(("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"))
SED_LONG_FLAGS = ("--quiet", "--silent", "--regexp-extended", "--posix", "--debug", "--sandbox", "--separate",
                  "--unbuffered", "--null-data", "--zero-terminated")
_SED_ADDR = r"(?:[0-9]+|\$|/(?:[^/\\\n]|\\.)*/)"
_SED_RANGE = rf"(?:{_SED_ADDR}\s*(?:,\s*{_SED_ADDR})?)?"
SED_PRINT_RE = re.compile(rf"\s*{_SED_RANGE}\s*[pd]?\s*")
SED_SUBST_RE = re.compile(rf"\s*{_SED_RANGE}\s*s/(?:[^/\\\n]|\\.)*/(?:[^/\\\n]|\\.)*/[gip]*\s*")
AWK_UNSAFE_RE = re.compile(r"[>|]|\bsystem\b|@\s*[A-Za-z_]")

RUNNER_NAMES = frozenset(("pytest", "py.test", "npm", "pnpm", "yarn", "bun", "npx", "bunx", "vitest", "jest",
                          "mocha", "node", "go", "cargo", "make", "uv"))
RUNNER_PATH_NAMES = frozenset(("pytest", "py.test", "vitest", "jest", "mocha"))
PYTHON_RE = re.compile(r"python(?:3(?:\.[0-9]+)?)?")
PYTHON_FLAGS = frozenset(("-I", "-B", "-u", "-E", "-s", "-O", "-OO"))
RUNNER_DENIED = frozenset(("--update", "--updateSnapshot", "--update-snapshots", "--snapshot-update", "--write",
                           "--fix"))
JS_OUTPUT_DENIED = frozenset(("--outputFile", "--output-file", "--output", "--coverageDirectory",
                              "--coverage-directory", "--reporter-option", "--reporter-options",
                              "--test-reporter-destination"))
PKG_DENIED = frozenset(("--script-shell", "--shell-emulator", "--userconfig", "--globalconfig", "--node-options",
                        "--prefix", "--cwd", "--dir", "--config", "--preload", "--require", "--import", "--loader",
                        "-C", "-r"))
NPM_ALLOWED_OPTIONS = frozenset(("-s", "--silent", "--if-present"))
PYTEST_DENIED_LONG = ("--rootdir", "--confcutdir", "--override-ini", "--config-file", "--basetemp", "--junitxml",
                      "--junit-xml", "--resultlog", "--result-log", "--report-log", "--html", "--json-report-file",
                      "--cov-report", "--debug", "--log-file", "--pastebin")
PYTEST_EXACT_OK = frozenset(("--co", "--cov"))
PYTEST_DENIED_SHORT = frozenset("pco")
PYTEST_VALUE_SHORT = frozenset("kmrnW")
GO_DENIED = frozenset(("exec", "toolexec", "o", "c", "coverprofile", "cpuprofile", "memprofile", "blockprofile",
                       "mutexprofile", "trace", "outputdir", "vettool", "modfile", "overlay", "pkgdir"))
CARGO_DENIED = frozenset(("--config", "-Z", "--target-dir"))
TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")
DEVICES = frozenset(("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"))
AGENT_REPORT_SUFFIX = "/skills/agent-report/bin/agent-report"
AGENT_WORKTREE_TAIL = ("skills", "agent-worktree", "bin", "agent-worktree")
AGENT_WORKTREE_READ = {
    "status": frozenset(("--json", "--session")),
    "map": frozenset(("--json", "--session", "--path")),
    "list": frozenset(("--json", "--all")),
}
AGENT_WORKTREE_ENV_PREFIXES = ("PYTHON", "PYENV_", "AGENT_WORKTREE_", "LD_", "DYLD_")


class Deny(Exception):
    pass


def check(command, env, kind, cwd=None):
    if not command or not command.strip():
        return None
    try:
        _Guard(env, kind, cwd).run(command)
    except Deny as e:
        return f"Orchestrator Bash guard ({kind}): {e}. {GUIDANCE}"
    return None


def protected(name):
    return name in PROTECTED_NAMES or name.upper().startswith("NPM_CONFIG_") or name.startswith(PROTECTED_PREFIXES)


def _inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def _abbrev(name, option, minimum=3):
    return len(name) >= minimum and option.startswith(name)


class Word:
    __slots__ = ("parts", "src")

    def __init__(self):
        self.parts = []
        self.src = ""

    def add(self, kind, text):
        if self.parts and self.parts[-1][0] == kind:
            self.parts[-1] = (kind, self.parts[-1][1] + text)
        else:
            self.parts.append((kind, text))

    def text(self):
        out = []
        for i, (kind, t) in enumerate(self.parts):
            if kind != "lit" and "$" in t:
                return None
            if i == 0 and kind == "raw" and t.startswith("~"):
                return None
            out.append(t)
        return "".join(out)

    def bare(self):
        if len(self.parts) == 1 and self.parts[0][0] == "raw" and "$" not in self.parts[0][1]:
            return self.parts[0][1]
        return None

    def unquoted(self):
        return "".join(VAR_TOKEN_RE.sub("_", t) for kind, t in self.parts if kind == "raw")

    def show(self):
        return self.src or "".join(t for _, t in self.parts)


def split_assignment(word):
    if not word.parts or word.parts[0][0] != "raw":
        return None
    m = ASSIGN_RE.match(word.parts[0][1])
    if not m:
        return None
    value = Word()
    rest = word.parts[0][1][m.end():]
    if rest:
        value.parts.append(("raw", rest))
    value.parts.extend(word.parts[1:])
    value.src = word.src
    return m.group(1), m.group(2) == "+", value


def check_param(inner):
    shown = f"${{{inner}}}"
    if "$(" in inner or "`" in inner or "$[" in inner:
        raise Deny(SUBST)
    if inner.startswith("(") or PARAM_ASSIGN_RE.match(inner) or ("[" in inner and "=" in inner):
        raise Deny(f"the parameter expansion `{shown}` is not allowed")
    if inner.startswith("!") and inner != "!":
        if not INDIRECT_OK_RE.fullmatch(inner):
            raise Deny(f"the indirect expansion `{shown}` is not allowed: the name it reads can carry an array "
                       "subscript like `a[$(cmd)]` that runs a command; delegate the work")
        return
    length = inner.startswith("#") and inner != "#"
    body = inner[1:] if length else inner
    m = PARAM_NAME_RE.match(body)
    if not m:
        raise Deny(f"the parameter expansion `{shown}` is not allowed")
    pos = m.end()
    if body.startswith("[", pos) and IDENT_RE.fullmatch(m.group(0)):
        end = body.find("]", pos)
        if end < 0 or not SUBSCRIPT_RE.fullmatch(body[pos + 1:end]):
            raise Deny(f"the array subscript in `{shown}` must be a plain integer, `@` or `*`: {ARITH_HINT}")
        pos = end + 1
    rest = body[pos:]
    if not rest:
        return
    if length:
        raise Deny(f"the parameter expansion `{shown}` is not allowed")
    if rest[0] == ":" and rest[1:2] not in ("-", "=", "+", "?"):
        bounds = rest[1:].split(":")
        if len(bounds) > 2 or not all(INT_RE.fullmatch(b.strip()) for b in bounds):
            raise Deny(f"the offset and length in `{shown}` must be plain integers: {ARITH_HINT}")
        return
    if rest[0] == "@":
        if len(rest) != 2 or rest[1] not in PARAM_TRANSFORMS:
            raise Deny(f"the transformation in `{shown}` is not allowed")
        return
    if rest[0] not in PARAM_OPS and rest[0] != ":":
        raise Deny(f"the parameter expansion `{shown}` is not allowed")
    check_nested_params(rest)


def check_nested_params(text):
    i = text.find("${")
    while i >= 0:
        depth, j = 1, i + 2
        while j < len(text) and depth:
            c = text[j]
            if c == "\\":
                j += 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            j += 1
        if depth:
            raise Deny("unclosed `${`")
        check_param(text[i + 2:j - 1])
        i = text.find("${", j)


class Lexer:
    def __init__(self, command):
        self.cmd = command
        self.n = len(command)
        self.i = 0
        self.tokens = []
        self.word = None
        self.start = 0
        self.pending = []
        self.want_delim = None

    def run(self):
        cmd, n = self.cmd, self.n
        while self.i < n:
            c = cmd[self.i]
            if c == "\\":
                self.backslash()
            elif c == "'":
                end = cmd.find("'", self.i + 1)
                if end < 0:
                    raise Deny("unclosed single quote")
                self.ensure().add("lit", cmd[self.i + 1:end])
                self.i = end + 1
            elif c == '"':
                self.double()
            elif c == "$":
                self.i = self.dollar(self.i, "raw")
            elif c == "`":
                raise Deny(BACKTICK)
            elif c in " \t":
                self.finish()
                self.i += 1
            elif c == "\n":
                self.newline()
            elif c == "#" and self.word is None:
                end = cmd.find("\n", self.i)
                self.i = n if end < 0 else end
            elif c in ";&|<>()":
                self.operator()
            else:
                self.ensure().add("raw", c)
                self.i += 1
        self.finish()
        if self.want_delim is not None:
            raise Deny("a heredoc `<<` has no delimiter word")
        if self.pending:
            raise Deny(f"the heredoc delimiter `{self.pending[0][0]}` has no terminator line")
        return self.tokens

    def ensure(self):
        if self.word is None:
            self.word = Word()
            self.start = self.i
        return self.word

    def finish(self):
        word = self.word
        if word is None:
            return
        word.src = self.cmd[self.start:self.i]
        self.tokens.append(word)
        self.word = None
        if self.want_delim is not None:
            delim = "".join(t for _, t in word.parts)
            quoted = any(kind != "raw" for kind, _ in word.parts)
            self.pending.append((delim, self.want_delim, quoted))
            self.want_delim = None

    def backslash(self):
        cmd, i = self.cmd, self.i
        if i + 1 < self.n and cmd[i + 1] == "\n":
            self.i = i + 2
            return
        if i + 1 < self.n:
            self.ensure().add("lit", cmd[i + 1])
            self.i = i + 2
        else:
            self.ensure().add("lit", "\\")
            self.i = i + 1

    def double(self):
        cmd, n = self.cmd, self.n
        word = self.ensure()
        i = self.i + 1
        while i < n:
            c = cmd[i]
            if c == '"':
                word.add("dq", "")
                self.i = i + 1
                return
            if c == "\\" and i + 1 < n and cmd[i + 1] in '$`"\\\n':
                if cmd[i + 1] != "\n":
                    word.add("lit", cmd[i + 1])
                i += 2
            elif c == "`":
                raise Deny(BACKTICK)
            elif c == "$":
                i = self.dollar(i, "dq")
            else:
                word.add("dq", c)
                i += 1
        raise Deny("unclosed double quote")

    def dollar(self, i, kind):
        cmd = self.cmd
        nxt = cmd[i + 1] if i + 1 < self.n else ""
        if nxt == "(":
            raise Deny(SUBST)
        if nxt == "[":
            raise Deny("arithmetic expansion `$[` is not allowed")
        if kind == "raw" and nxt in ("'", '"'):
            raise Deny("`$'…'` and `$\"…\"` quoting is not allowed")
        if nxt == "{":
            end = self.brace_end(i + 2)
            check_param(cmd[i + 2:end])
            self.ensure().add(kind, cmd[i:end + 1])
            return end + 1
        self.ensure().add(kind, "$")
        return i + 1

    def brace_end(self, j):
        cmd, depth = self.cmd, 1
        while j < self.n:
            c = cmd[j]
            if c == "\\":
                j += 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return j
            j += 1
        raise Deny("unclosed `${`")

    def operator(self):
        cmd, i = self.cmd, self.i
        op = next(o for o in OPERATORS if cmd.startswith(o, i))
        word, fd = self.word, ""
        if (op[0] in "<>" and word is not None and self.want_delim is None and len(word.parts) == 1
                and word.parts[0][0] == "raw" and re.fullmatch(r"[0-9]+", word.parts[0][1])):
            fd = word.parts[0][1]
            self.word = None
        else:
            self.finish()
        if op in ("<(", ">("):
            raise Deny(f"process substitution `{op}` is not allowed")
        if op == "(" and cmd.startswith("((", i):
            raise Deny(f"the arithmetic command `((` is not allowed: {ARITH_HINT}")
        if op in (";;", ";&", ";;&"):
            raise Deny(DENIED_COMMANDS["case"])
        if self.want_delim is not None:
            raise Deny("a heredoc `<<` has no delimiter word")
        self.tokens.append(fd + op)
        if op in ("<<", "<<-"):
            self.want_delim = op == "<<-"
        self.i = i + len(op)

    def newline(self):
        self.finish()
        if self.want_delim is not None:
            raise Deny("a heredoc `<<` has no delimiter word")
        self.tokens.append("\n")
        self.i += 1
        if self.pending:
            self.read_heredocs()

    def read_heredocs(self):
        cmd, n = self.cmd, self.n
        for delim, strip, quoted in self.pending:
            while True:
                if self.i >= n:
                    raise Deny(f"the heredoc delimiter `{delim}` has no terminator line")
                end = cmd.find("\n", self.i)
                line = cmd[self.i:] if end < 0 else cmd[self.i:end]
                self.i = n if end < 0 else end + 1
                if (line.lstrip("\t") if strip else line) == delim:
                    break
                if not quoted:
                    if "$(" in line or "$[" in line:
                        raise Deny(SUBST)
                    if "`" in line:
                        raise Deny(BACKTICK)
                    check_nested_params(line)
        self.pending = []


class Segment:
    __slots__ = ("tokens", "prev", "next", "depth")

    def __init__(self, tokens, prev, nxt, depth):
        self.tokens, self.prev, self.next, self.depth = tokens, prev, nxt, depth


def _test_keyword_position(cur):
    prev = None
    for t in cur:
        bare = t.bare() if isinstance(t, Word) else None
        if not (bare in KEYWORDS or bare == "time" or (bare == "-p" and prev == "time")):
            return False
        prev = bare
    return True


def split_segments(tokens):
    for k in range(len(tokens) - 2):
        if isinstance(tokens[k], Word) and tokens[k + 1] == "(" and tokens[k + 2] == ")":
            raise Deny(DENIED_COMMANDS["function"])
    segments, cur, prev, depth, in_test = [], [], None, 0, False
    for tok in tokens:
        if in_test:
            if isinstance(tok, Word):
                in_test = tok.bare() != "]]"
            elif tok in DBL_OPS:
                op = Word()
                op.parts.append(("op", tok))
                op.src = tok
                tok = op
            else:
                raise Deny(f"the operator `{tok}` is not allowed inside `[[ … ]]`")
            cur.append(tok)
            continue
        if isinstance(tok, Word) and tok.bare() == "[[" and _test_keyword_position(cur):
            in_test = True
            cur.append(tok)
            continue
        if isinstance(tok, str) and tok in SEPARATORS:
            if tok == "\n" and not cur:
                continue
            segments.append(Segment(cur, prev, tok, depth))
            cur = []
            if tok == "(":
                depth += 1
            elif tok == ")":
                depth -= 1
                if depth < 0:
                    raise Deny("unbalanced `)`")
            prev = tok
        else:
            cur.append(tok)
    if in_test:
        raise Deny("`[[` has no closing `]]`")
    segments.append(Segment(cur, prev, None, depth))
    return segments


class _Guard:
    def __init__(self, env, kind, cwd):
        from . import pre_tool
        self.pre_tool = pre_tool
        self.env = env
        self.kind = kind
        start = os.path.normpath(cwd) if isinstance(cwd, str) and os.path.isabs(cwd) else None
        self.cwds = {start}
        self.vars = {"PWD": start if start else DYNAMIC, "OLDPWD": DYNAMIC}
        self.assign_values = []
        self.assigned_names = set()
        self.worktree_call = False
        self.cd_into_roots = False
        self.control = 0
        self.unconditional = True
        self.root = pre_tool.artifacts_root(env)
        roots = set(TEMP_ROOTS)
        tmpdir = env.get("TMPDIR") or ""
        if os.path.isabs(tmpdir):
            roots.add(tmpdir)
        self.temp_roots = {os.path.realpath(r) for r in roots} | roots
        project = env.get("CLAUDE_PROJECT_DIR")
        self.project_dirs = {os.path.realpath(project)} if isinstance(project, str) and os.path.isabs(project) else set()

    def run(self, command):
        for seg in split_segments(Lexer(command).run()):
            self.segment(seg)
        if self.worktree_call:
            for name in sorted(self.assigned_names):
                if name.startswith(AGENT_WORKTREE_ENV_PREFIXES):
                    raise Deny(f"setting `{name}` in a command that runs `agent-worktree` is not allowed: it changes "
                               "which interpreter or code the CLI runs")

    def segment(self, seg):
        redirects, words = [], []
        toks = seg.tokens
        k = 0
        while k < len(toks):
            tok = toks[k]
            if isinstance(tok, Word):
                words.append(tok)
                k += 1
                continue
            m = REDIRECT_RE.fullmatch(tok)
            if not m:
                raise Deny(f"the operator `{tok}` is not allowed here")
            if k + 1 >= len(toks) or not isinstance(toks[k + 1], Word):
                raise Deny(f"the redirect `{tok}` has no target")
            redirects.append((m.group(2), toks[k + 1]))
            k += 2

        i, prefix, wrapper = 0, [], False
        while i < len(words):
            w = words[i]
            bare = w.bare()
            if not wrapper:
                a = split_assignment(w)
                if a:
                    self.check_name(a[0])
                    prefix.append(a)
                    i += 1
                    continue
                if bare in KEYWORDS:
                    if bare in OPENERS:
                        self.control += 1
                    i += 1
                    continue
                if bare == "for" and not prefix:
                    self.for_header(words[i + 1:])
                    self.control += 1
                    self.check_redirects(redirects)
                    return
            if bare == "time":
                i += 1
                while i < len(words) and (words[i].text() or "").startswith("-"):
                    if words[i].text() != "-p":
                        raise Deny(f"`time {words[i].show()}` is not allowed")
                    i += 1
                continue
            if bare == "env":
                wrapper = True
                i += 1
                while i < len(words) and split_assignment(words[i]):
                    a = split_assignment(words[i])
                    self.check_name(a[0])
                    prefix.append(a)
                    i += 1
                if i < len(words) and (words[i].text() or "-").startswith("-"):
                    raise Deny("`env` options are not allowed")
                continue
            if bare == "timeout":
                i += 1
                duration = words[i].text() if i < len(words) else None
                if not duration or duration.startswith("-"):
                    raise Deny("`timeout` accepts only a duration before the command")
                i += 1
                wrapper = True
                continue
            if bare == "nice":
                i += 1
                wrapper = True
                nxt = words[i].text() if i < len(words) else None
                if nxt == "-n":
                    i += 2
                elif nxt and re.fullmatch(r"-[0-9]+", nxt):
                    i += 1
                elif nxt and nxt.startswith("-"):
                    raise Deny(f"`nice {nxt}` is not allowed")
                continue
            break

        self.unconditional = (seg.depth == 0 and self.control == 0 and seg.prev in (None, ";", "\n")
                              and seg.next not in ("|", "|&", "&"))
        rest = words[i:]
        if rest and not prefix and not wrapper and rest[0].bare() in CLOSERS:
            if len(rest) > 1:
                raise Deny(f"unexpected words after `{rest[0].bare()}`")
            self.control = max(0, self.control - 1)
            self.check_redirects(redirects)
            return
        self.check_redirects(redirects)
        argv = self.expand_argv0(rest)
        if argv is None:
            if prefix and not wrapper:
                for name, append, value in prefix:
                    self.persist(name, append, value)
            else:
                self.mark_prefix(prefix)
            return
        self.mark_prefix(prefix)
        name, extra, args = argv
        self.dispatch(name, extra, args)

    def check_name(self, name):
        if protected(name):
            raise Deny(f"setting `{name}` is not allowed")
        self.assigned_names.add(name)

    def for_header(self, words):
        name = words[0].bare() if words else None
        if not name or not IDENT_RE.fullmatch(name):
            raise Deny("only `for NAME in WORDS` loops are allowed")
        self.check_name(name)
        self.vars[name] = DYNAMIC

    def value_of(self, value):
        try:
            return self.expand(value, strict=True, split=False, glob=False)
        except Deny:
            return None

    def persist(self, name, append, value):
        val = self.value_of(value)
        if append and val is not None:
            old = self.vars.get(name, MISSING)
            old = self.env.get(name, "") if old is MISSING else old
            val = None if old is DYNAMIC else old + val
        self.assign_values.append((name, val))
        current = self.vars.get(name, MISSING)
        current = self.env.get(name) if current is MISSING else current
        if self.unconditional and val is not None:
            self.vars[name] = val
        elif val is None or current != val:
            self.vars[name] = DYNAMIC

    def mark_prefix(self, prefix):
        for name, _append, value in prefix:
            val = self.value_of(value)
            self.assign_values.append((name, val))
            current = self.vars.get(name, MISSING)
            current = self.env.get(name) if current is MISSING else current
            if val is None or current != val:
                self.vars[name] = DYNAMIC

    def lookup(self, name, strict):
        v = self.vars.get(name, MISSING)
        if v is DYNAMIC:
            if strict:
                raise Deny(f"`${name}` is set at run time and cannot be checked")
            return ""
        if v is MISSING:
            v = self.env.get(name)
        if v is None:
            if strict:
                raise Deny(f"`${name}` is not set")
            return ""
        return v

    def var_token(self, tok, strict):
        if tok.startswith("${"):
            inner = tok[2:-1]
            if IDENT_RE.fullmatch(inner):
                return self.lookup(inner, strict)
            if strict:
                raise Deny(f"the expansion `{tok}` cannot be checked")
            return ""
        if IDENT_RE.fullmatch(tok[1:]):
            return self.lookup(tok[1:], strict)
        if strict:
            raise Deny(f"the special parameter `{tok}` cannot be checked")
        return ""

    def literal_seg(self, text, kind, strict, glob, segs):
        if strict and glob and kind == "raw" and GLOB_RE.search(text):
            raise Deny(f"the unquoted glob `{text}` is not allowed here; quote it")
        segs.append((text, False))

    def expand(self, word, strict=True, split=True, glob=True):
        segs, quoted = [], False
        for idx, (kind, text) in enumerate(word.parts):
            if kind == "lit":
                segs.append((text, False))
                quoted = True
                continue
            if kind == "dq":
                quoted = True
            if idx == 0 and kind == "raw" and text.startswith("~"):
                user = re.match(r"~([^/]*)", text).group(1)
                if user:
                    if strict:
                        raise Deny(f"`~{user}` paths are not allowed")
                else:
                    segs.append((self.lookup("HOME", strict), False))
                    text = text[1:]
            pos = 0
            for m in VAR_TOKEN_RE.finditer(text):
                self.literal_seg(text[pos:m.start()], kind, strict, glob, segs)
                tok = m.group(0)
                if strict and kind == "raw" and not tok.startswith("${") and ZSH_MODIFIER_RE.match(text, m.end()):
                    raise Deny(f"the modifier after `{tok}` cannot be checked; use `${{…}}` without modifiers")
                val = self.var_token(tok, strict)
                if strict and glob and kind == "raw" and GLOB_RE.search(val):
                    raise Deny(f"the unquoted `{tok}` expands to a glob; quote it")
                segs.append((val, kind == "raw"))
                pos = m.end()
            self.literal_seg(text[pos:], kind, strict, glob, segs)
        if strict and glob and BRACE_RE.search(word.unquoted()):
            raise Deny(f"brace expansion in `{word.show()}` is not allowed")
        if not split:
            return "".join(t for t, _ in segs)
        fields, cur, have = [], "", False
        for text, splittable in segs:
            if not splittable:
                cur += text
                have = have or bool(text)
                continue
            for ch in text:
                if ch in " \t\n":
                    if have:
                        fields.append(cur)
                    cur, have = "", False
                else:
                    cur += ch
                    have = True
        if have:
            fields.append(cur)
        if not fields and quoted:
            fields = [""]
        return fields

    def strict_args(self, extra, words):
        return list(extra) + [f for w in words for f in self.expand(w)]

    def expand_argv0(self, words):
        for k, w in enumerate(words):
            if w.bare() in ("[", "[["):
                return w.bare(), [], words[k + 1:]
            fields = self.expand(w)
            if fields:
                return fields[0], fields[1:], words[k + 1:]
        return None

    def check_redirects(self, redirects):
        for op, word in redirects:
            if op in INPUT_OPS:
                continue
            if op == ">&" and FD_DUP_RE.fullmatch(word.text() or ""):
                continue
            bad = TARGET_UNSAFE_RE.search(word.unquoted())
            if bad:
                raise Deny(f"the unquoted `{bad.group(0)}` in the redirect target `{word.show()}` is not allowed")
            self.check_write_path(self.expand(word, strict=True, split=False), word.show())

    def check_write_path(self, text, shown):
        if text in DEVICES or DEV_FD_RE.fullmatch(text):
            return
        if not text.startswith("/"):
            raise Deny(f"the relative write target `{shown}` is not allowed; use an absolute path")
        real = os.path.realpath(text)
        joined = os.path.join(os.path.realpath(os.path.dirname(text)), os.path.basename(text))
        for path in (real, joined):
            reason = self.write_denial(path)
            if reason:
                raise Deny(reason.format(shown=shown))

    def write_denial(self, path):
        from ..artifacts import is_inside
        if self.root and is_inside(path, self.root):
            rel = os.path.relpath(os.path.realpath(path), self.root).replace(os.sep, "/")
            if policy.write_scope_allows(self.kind, rel):
                return None
            return ("the implementer may write only prompts/ and implementation-<n>.md in the artifacts directory, "
                    "not `{shown}`")
        if self.in_temp(path):
            return None
        return "`{shown}` is outside the allowed write targets"

    def in_temp(self, path):
        real = os.path.realpath(path)
        if not any(_inside(real, r) for r in self.temp_roots):
            return False
        return not any(_inside(real, p) for p in self.project_dirs)

    def in_roots(self, path):
        from ..artifacts import is_inside
        if self.root and is_inside(path, self.root):
            return True
        return self.in_temp(path)

    def dispatch(self, name, extra, words):
        if name in DENIED_COMMANDS:
            raise Deny(DENIED_COMMANDS[name])
        if name in SHELLS:
            raise Deny(f"`{name}` runs a new shell")
        if name in PLAIN:
            return
        handler = BUILTINS.get(name)
        if handler:
            return handler(self, extra, words)
        tool = TOOLS.get(name)
        if tool:
            return tool(self, self.strict_args(extra, words))
        if name in RUNNER_NAMES or PYTHON_RE.fullmatch(name):
            return self.runner(name, self.strict_args(extra, words))
        path = name
        if "/" in name and not name.startswith(("/", "~")):
            cwds = list(self.cwds)
            if len(cwds) != 1 or cwds[0] is None:
                raise Deny(f"the relative command path `{name}` cannot be resolved")
            path = os.path.join(cwds[0], name)
        resolved = self.resolve_command(path)
        if resolved:
            from . import common
            if resolved in common.cli_realpaths():
                return self.our_cli(extra, words)
            if self.is_agent_report(resolved):
                return
            if self.is_vault(resolved):
                return self.vault(self.strict_args(extra, words))
            if self.is_agent_worktree(resolved):
                return self.agent_worktree(self.strict_args(extra, words))
            if "/" in name:
                base = os.path.basename(name)
                if base in RUNNER_PATH_NAMES or PYTHON_RE.fullmatch(base):
                    if self.in_roots(resolved) or self.in_roots(path):
                        raise Deny(f"`{name}` is inside the artifacts or a temp directory")
                    return self.runner(base, self.strict_args(extra, words))
        raise Deny(f"`{name}` is not an allowed command")

    def resolve_command(self, path):
        if "/" in path or path.startswith("~"):
            return self.pre_tool.resolve_argv0(path, self.env)
        dirs = [d for d in (self.env.get("PATH") or "").split(os.pathsep) if d.startswith("/")]
        if not dirs:
            return None
        found = shutil.which(path, path=os.pathsep.join(dirs))
        return os.path.realpath(found) if found else None

    def is_agent_report(self, real):
        if not real.endswith(AGENT_REPORT_SUFFIX) or not os.path.isfile(real):
            return False
        config = str(core.claude_config_dir(self.env))
        return any(_inside(real, os.path.realpath(os.path.join(config, "plugins", d, "agent-report")))
                   for d in ("cache", "marketplaces"))

    def is_vault(self, real):
        if not real.endswith(self.pre_tool.VAULT_CLI_SUFFIX) or not os.path.isfile(real):
            return False
        return any(_inside(real, root) for root in self.pre_tool.vault_trusted_roots(self.env))

    def is_agent_worktree(self, real):
        if not os.path.isfile(real):
            return False
        override = self.env.get("AGENT_WORKTREE_CLI")
        if override and os.path.isfile(override) and real == os.path.realpath(override):
            return True
        home = self.env.get("HOME") or str(core.home())
        configs = {os.path.realpath(os.path.join(home, ".claude")),
                   os.path.realpath(str(core.claude_config_dir(self.env)))}
        for config in configs:
            root = os.path.join(config, "plugins", "cache", "agent-worktree", "agent-worktree")
            if not _inside(real, root):
                continue
            parts = os.path.relpath(real, root).split(os.sep)
            if len(parts) == 5 and parts[0] not in ("", ".", "..") and tuple(parts[1:]) == AGENT_WORKTREE_TAIL:
                return True
        return False

    def agent_worktree(self, args):
        sub = args[0] if args else None
        allowed = AGENT_WORKTREE_READ.get(sub)
        if allowed is None:
            raise Deny(f"`agent-worktree {' '.join(args[:1])}` is not a read-only agent-worktree command")
        for a in args[1:]:
            if a.startswith("-") and a.split("=", 1)[0] not in allowed:
                raise Deny(f"`agent-worktree {sub} {a.split('=', 1)[0]}` is not a read-only agent-worktree command")
        self.worktree_call = True

    def vault(self, args):
        sub = args[0] if args else None
        if sub not in self.pre_tool.VAULT_READ_FLAGS or not self.pre_tool.vault_flags_allowed(sub, args[1:]):
            raise Deny(f"`vault {' '.join(args[:1])}` is not a read-only vault command")

    def our_cli(self, extra, words):
        sub = next(iter(extra), None)
        for word in words:
            if sub is not None:
                break
            sub = next(iter(self.expand(word)), None)
        if sub == "setup":
            raise Deny("`herdr-agent setup` changes the Claude Code settings")
        if sub == "render":
            raise Deny("`herdr-agent render` is not needed: the pages are made on every write and by `done`")
        if sub == "review":
            args = self.strict_args(extra, words)[1:]
            values = self.pre_tool.review_option_values(args, "--out")
            if values is None:
                raise Deny("`herdr-agent review --out` has no value")
            from ..artifacts import is_inside
            for v in values:
                if self.root is None or not v.startswith("/") or not is_inside(v, self.root):
                    raise Deny(f"`herdr-agent review --out {v}` is outside the artifacts directory")
        elif sub == "gc":
            args = self.strict_args(extra, words)[1:]
            if "--artifacts" in args and "--dry-run" not in args:
                raise Deny("`herdr-agent gc --artifacts` deletes artifacts; only `--dry-run` is allowed")

    def change_dir(self, name, extra, words):
        target = None
        if name != "popd":
            args = list(extra)
            for w in words:
                try:
                    args.append(self.expand(w, strict=True, split=False))
                except Deny:
                    args.append(None)
            args = [a for a in args if a is None or a not in ("-L", "-P", "-e", "-@")]
            if not args:
                target = self.env.get("HOME") if self.vars.get("HOME", MISSING) is MISSING else self.vars["HOME"]
                target = target if isinstance(target, str) else None
            elif args[0] is not None and args[0] != "-" and not args[0].startswith("+"):
                target = args[0]
            if target and not target.startswith("/") and self.env.get("CDPATH"):
                target = None
        news = set()
        for cwd in self.cwds:
            raw = target
            if target is not None and not target.startswith("/"):
                raw = os.path.join(cwd, target) if cwd else None
            if raw is None:
                news.add(None)
                continue
            logical = os.path.normpath(raw)
            news.add(logical)
            if os.path.realpath(raw) != os.path.realpath(logical):
                news.add(raw)
        for new in news:
            if new is not None and self.in_roots(os.path.realpath(new)):
                self.cd_into_roots = True
        self.cwds = news if self.unconditional else self.cwds | news
        only = list(self.cwds)
        self.vars["PWD"] = only[0] if len(only) == 1 and only[0] else DYNAMIC
        self.vars["OLDPWD"] = DYNAMIC

    def literal_args(self, extra, words):
        return list(extra) + [w.text() for w in words]

    def assigned_name(self, name, what):
        if name is None or not IDENT_RE.fullmatch(name):
            raise Deny(f"`{what}` must name a literal variable")
        self.check_name(name)
        self.vars[name] = DYNAMIC

    def b_read(self, extra, words):
        args = self.literal_args(extra, words)
        if any(a is None for a in args):
            raise Deny("`read` must name literal variables")
        k, names = 0, []
        while k < len(args):
            a = args[k]
            k += 1
            if a == "--":
                names.extend(args[k:])
                break
            if not a.startswith("-") or a == "-":
                names.append(a)
                continue
            for j, ch in enumerate(a[1:], 1):
                if ch in READ_VALUE_FLAGS:
                    value = a[j + 1:]
                    if not value:
                        value = args[k] if k < len(args) else ""
                        k += 1
                    if ch == "a":
                        names.append(value)
                    break
        for name in names:
            if not IDENT_RE.fullmatch(name):
                raise Deny(f"`read` must name plain variables, not `{name}`: an array subscript like "
                           "`a[$(cmd)]` in a name runs a command; delegate the work")
            self.check_name(name)
            self.vars[name] = DYNAMIC

    def b_printf(self, extra, words):
        args = self.literal_args(extra, words)
        for k, a in enumerate(args):
            if a == "-v":
                self.assigned_name(args[k + 1] if k + 1 < len(args) else None, "printf -v")
            elif a and a.startswith("-v") and len(a) > 2:
                self.assigned_name(a[2:], "printf -v")

    def b_wait(self, extra, words):
        args = self.literal_args(extra, words)
        for k, a in enumerate(args):
            if a == "-p":
                self.assigned_name(args[k + 1] if k + 1 < len(args) else None, "wait -p")

    def b_export(self, extra, words):
        if extra:
            raise Deny("`export` must name literal variables")
        for w in words:
            a = split_assignment(w)
            if a:
                self.check_name(a[0])
                self.persist(*a)
                continue
            t = w.text()
            if t == "-p":
                continue
            if t is None or not IDENT_RE.fullmatch(t):
                raise Deny(f"`export {w.show()}` is not allowed")
            self.check_name(t)

    def b_set(self, extra, words):
        args = self.literal_args(extra, words)
        k = 0
        while k < len(args):
            a = args[k]
            if a is None:
                raise Deny("`set` arguments must be literal")
            if a == "--":
                return
            m = SET_FLAGS_RE.fullmatch(a)
            if not m or len(a) < 2:
                raise Deny(f"`set {a}` is not allowed")
            if m.group(1):
                option = args[k + 1] if k + 1 < len(args) else None
                if option is not None and option not in SET_OPTIONS:
                    raise Deny(f"`set -o {option}` is not allowed")
                k += 1
            k += 1

    def b_double_bracket(self, extra, words):
        for w in words:
            for m in ARITH_ASSIGN_RE.finditer("".join(t for _, t in w.parts)):
                self.check_name(m.group(1))
        closers = [k for k, w in enumerate(words) if w.bare() == "]]"]
        if closers and closers[0] != len(words) - 1:
            raise Deny("unexpected words after `]]`")
        for k, w in enumerate(words):
            if w.parts[:1] and w.parts[0][0] == "op":
                continue
            op = w.text()
            if op in ARITH_OPS:
                for n in (k - 1, k + 1):
                    if 0 <= n < len(words):
                        self.arith_operand(words[n], op)
            elif op in ("-v", "-R") and k + 1 < len(words):
                self.var_name_operand(self.static_value(words[k + 1]), words[k + 1].show(), op)

    def b_test(self, extra, words):
        items = [(a, a) for a in extra]
        for w in words:
            value = self.static_value(w)
            split = any(kind == "raw" and "$" in t for kind, t in w.parts)
            if GLOB_RE.search(w.unquoted()) or (split and value is not None and GLOB_RE.search(value)):
                raise Deny(f"the unquoted glob in `{w.show()}` is not allowed in `test`; quote it")
            if value is None:
                if split:
                    raise Deny(f"the unquoted `{w.show()}` in `test` is set at run time and cannot be checked; "
                               "quote it")
                items.append((None, w.show()))
            elif split:
                items.extend((f, f) for f in value.split())
            else:
                items.append((value, w.show()))
        for k in range(1, len(items)):
            prev, (value, shown) = items[k - 1][0], items[k]
            if prev in ("-v", "-R"):
                self.var_name_operand(value, shown, prev)
            elif prev is None and (value is None or "[" in value):
                raise Deny(f"`{shown}` follows a value set at run time in `test`, which may be `-v`; "
                           "an array subscript in its operand runs a command; delegate the work")

    def var_name_operand(self, value, shown, op):
        if value is None or not VAR_NAME_RE.fullmatch(value):
            raise Deny(f"the operand `{shown}` of `{op}` must be a plain variable name: an array subscript "
                       "like `a[$(cmd)]` in it runs a command; use a plain name or delegate the work")

    def arith_operand(self, word, op):
        value = self.static_value(word)
        if value is None:
            raise Deny(f"the operand `{word.show()}` of `{op}` is set at run time and cannot be checked: "
                       f"{ARITH_HINT}")
        if value.strip() and not INT_RE.fullmatch(value.strip()):
            raise Deny(f"the operand `{word.show()}` of `{op}` must be a plain integer or a variable holding "
                       f"one: {ARITH_HINT}")

    def static_value(self, word):
        out = []
        for kind, text in word.parts:
            if kind == "lit":
                out.append(text)
                continue
            pos = 0
            for m in VAR_TOKEN_RE.finditer(text):
                out.append(text[pos:m.start()])
                value = self.token_value(m.group(0))
                if value is None:
                    return None
                out.append(value)
                pos = m.end()
            out.append(text[pos:])
        return "".join(out)

    def token_value(self, tok):
        if tok in INTEGER_TOKENS or tok.startswith("${#"):
            return "0"
        name = tok[2:-1] if tok.startswith("${") else tok[1:]
        if not IDENT_RE.fullmatch(name):
            return None
        value = self.vars.get(name, MISSING)
        if value is DYNAMIC:
            return None
        if value is MISSING:
            value = self.env.get(name)
        return value or ""

    def b_command(self, extra, words):
        args = self.literal_args(extra, words)
        if not args or args[0] != "-v":
            raise Deny("`command` is allowed only as `command -v`")

    def b_cd(self, extra, words):
        self.change_dir("cd", extra, words)

    def git(self, args):
        i, dirs, repo_paths = 0, set(self.cwds), []
        while i < len(args):
            a = args[i]
            if a == "-C":
                if i + 1 >= len(args):
                    raise Deny("`git -C` needs a path")
                dirs = self.git_chdir(dirs, args[i + 1])
                i += 2
                continue
            if a in ("--git-dir", "--work-tree"):
                if i + 1 >= len(args):
                    raise Deny(f"`git {a}` needs a path")
                repo_paths.append((a, args[i + 1]))
                i += 2
                continue
            if a.startswith(("--git-dir=", "--work-tree=")):
                repo_paths.append(tuple(a.split("=", 1)))
                i += 1
                continue
            if a in ("--no-pager", "-P"):
                i += 1
                continue
            if a.startswith("-C"):
                raise Deny(f"the git option `{a}` is not allowed; use `git -C <path>`")
            if a.startswith("-c") or a.startswith("--config-env"):
                raise Deny("`git -c` sets configuration and is not allowed")
            if a.startswith("-"):
                raise Deny(f"the git option `{a}` is not allowed")
            break
        self.git_context(dirs, repo_paths)
        if i >= len(args):
            return
        sub, rest = args[i], args[i + 1:]
        for a in rest:
            if a.startswith("--"):
                opt = a.split("=", 1)[0]
                if any(_abbrev(opt, d) for d in GIT_DENIED_LONG):
                    raise Deny(f"`git {sub} {a}` writes a file or runs a command")
            elif a.startswith("-"):
                if sub == "ls-remote" and a.startswith("-u"):
                    raise Deny("`git ls-remote -u` runs a command")
                if sub == "grep" and "O" in a:
                    raise Deny("`git grep -O` runs a command")
        if sub == "ls-remote":
            self.git_repositories(dirs, sub, rest)
        elif sub == "remote" and rest[:1] == ["show"]:
            self.git_repositories(dirs, "remote show", rest[1:])
        if sub in GIT_READ:
            return
        checker = GIT_CONDITIONAL.get(sub)
        if checker is None or not checker(rest):
            shown = f"{sub} {rest[0]}" if sub in GIT_CONDITIONAL and rest else sub
            raise Deny(f"`git {shown}` is not a read-only git command")

    def git_chdir(self, dirs, path):
        if path.startswith("/"):
            return {path}
        news = set()
        for d in dirs:
            if d is None:
                raise Deny(f"the relative path in `git -C {path}` cannot be resolved")
            news.add(os.path.join(d, path))
        return news

    def git_repositories(self, dirs, shown, args):
        positional = False
        for a in args:
            if not positional and a == "--":
                positional = True
                continue
            if not positional and a.startswith("-"):
                continue
            path = self.git_local_path(a, shown)
            if path is None:
                continue
            for d in dirs:
                if d is None and not path.startswith("/"):
                    raise Deny(f"the repository `{a}` of `git {shown}` cannot be resolved")
                full = path if path.startswith("/") else os.path.join(d, path)
                if self.in_roots(os.path.realpath(full)):
                    raise Deny(f"`git {shown} {a}` points into the artifacts or a temp directory and may run "
                               "commands from a self-authored repository config")

    @staticmethod
    def git_local_path(url, shown):
        if GIT_HELPER_RE.match(url):
            raise Deny(f"`git {shown} {url}` uses a remote helper")
        scheme = GIT_SCHEME_RE.match(url)
        if scheme:
            if scheme.group(1).lower() != "file":
                return None
            path = url[scheme.end():]
            if "%" in path:
                raise Deny(f"the file URL `{url}` of `git {shown}` cannot be resolved")
            return path or "/"
        colon, slash = url.find(":"), url.find("/")
        if colon != -1 and (slash == -1 or colon < slash):
            return None
        return url

    def git_context(self, dirs, repo_paths):
        if self.cd_into_roots:
            raise Deny("`git` after `cd` into the artifacts or a temp directory may run commands from a "
                       "self-authored repository config")
        for d in dirs:
            if d is None:
                raise Deny("the working directory of `git` cannot be determined")
            if self.in_roots(os.path.realpath(d)):
                raise Deny(f"`git` runs in `{d}`, inside the artifacts or a temp directory, and may run commands "
                           "from a self-authored repository config")
        for opt, path in repo_paths:
            for d in dirs:
                full = path if path.startswith("/") else os.path.join(d, path)
                if self.in_roots(os.path.realpath(full)):
                    raise Deny(f"`git {opt} {path}` points into the artifacts or a temp directory and may run "
                               "commands from a self-authored repository config")

    def runner_context(self, args):
        if self.cd_into_roots:
            raise Deny("a test run after `cd` into the artifacts or a temp directory runs self-authored code")
        for cwd in self.cwds:
            if cwd is None:
                raise Deny("the working directory of the test run cannot be determined")
            if self.in_roots(os.path.realpath(cwd)):
                raise Deny(f"the test run starts in `{cwd}`, inside the artifacts or a temp directory")
        for name, val in self.assign_values:
            if val is None:
                raise Deny(f"the value of `{name}` cannot be checked before a test run")
            if self.path_hits(val):
                raise Deny(f"`{name}={val}` points into the artifacts or a temp directory; "
                           "test runners may not run self-authored code")
        for a in args:
            if self.path_hits(a):
                raise Deny(f"`{a}` is inside the artifacts or a temp directory; "
                           "test runners may not run self-authored code")

    def path_hits(self, value):
        candidates = {value}
        if "=" in value:
            rhs = value.split("=", 1)[1]
            candidates.add(rhs)
            candidates.update(re.split(r"[:,]", rhs))
        candidates.update(value.split(":"))
        if re.match(r"-[A-Za-z]", value):
            candidates.add(value[2:])
        for c in candidates:
            if not c:
                continue
            for cwd in self.cwds:
                path = c if c.startswith("/") else os.path.join(cwd or "/", c)
                if self.in_roots(os.path.realpath(path)):
                    return True
        return False

    def runner(self, name, args):
        self.runner_context(args)
        self.runner_args(name, args)

    def runner_args(self, name, args):
        for a in args:
            if a.split("=", 1)[0] in RUNNER_DENIED:
                raise Deny(f"`{name} {a}` rewrites files")
        if PYTHON_RE.fullmatch(name):
            return self.python(name, args)
        if name in ("pytest", "py.test"):
            return self.pytest(args)
        if name in ("vitest", "jest", "mocha"):
            return self.js_runner(name, args)
        if name in ("npx", "bunx"):
            return self.npx(name, args)
        if name in ("npm", "pnpm", "yarn", "bun"):
            return self.package_manager(name, args)
        if name == "node":
            if not args or args[0] != "--test":
                raise Deny("`node` is allowed only as `node --test`")
            for a in args[1:]:
                if a.startswith("-") and (not a.startswith("--test-") or
                                          a.split("=", 1)[0] == "--test-reporter-destination"):
                    raise Deny(f"`node --test {a}` is not allowed")
            return
        if name == "go":
            if not args or args[0] not in ("test", "vet"):
                raise Deny("`go` is allowed only as `go test` or `go vet`")
            for a in args[1:]:
                if a.startswith("-") and a.lstrip("-").split("=", 1)[0] in GO_DENIED:
                    raise Deny(f"`go {args[0]} {a}` writes files or runs a command")
            return
        if name == "cargo":
            if not args or args[0] != "test":
                raise Deny("`cargo` is allowed only as `cargo test`")
            for a in args[1:]:
                if a.split("=", 1)[0] in CARGO_DENIED or a.startswith("-Z"):
                    raise Deny(f"`cargo test {a}` is not allowed")
            return
        if name == "make":
            if args not in (["test"], ["check"]):
                raise Deny("`make` is allowed only as `make test` or `make check` without arguments")
            return
        if name == "uv":
            if len(args) < 2 or args[0] != "run":
                raise Deny("`uv` is allowed only as `uv run <test command>`")
            inner = args[1]
            if inner not in RUNNER_NAMES - {"uv"} and not PYTHON_RE.fullmatch(inner):
                raise Deny(f"`uv run {inner}` is not a test runner")
            return self.runner_args(inner, args[2:])
        raise Deny(f"`{name}` is not an allowed command")

    def python(self, name, args):
        i = 0
        while i < len(args):
            a = args[i]
            if a in PYTHON_FLAGS:
                i += 1
            elif a in ("-W", "-X"):
                i += 2
            elif a.startswith(("-W", "-X")):
                i += 1
            else:
                break
        a = args[i] if i < len(args) else None
        if a == "-c":
            raise Deny(f"`{name} -c` runs inline code")
        if a == "-":
            raise Deny(f"`{name} -` runs code from stdin")
        module, rest = None, []
        if a == "-m" and i + 1 < len(args):
            module, rest = args[i + 1], args[i + 2:]
        elif a and a.startswith("-m") and len(a) > 2:
            module, rest = a[2:], args[i + 1:]
        if module not in ("unittest", "pytest"):
            raise Deny(f"`{name}` may run only `-m unittest` or `-m pytest`")
        if module == "pytest":
            self.pytest(rest)

    def pytest(self, args):
        for a in args:
            if a.startswith("--"):
                opt = a.split("=", 1)[0]
                if opt not in PYTEST_EXACT_OK and any(_abbrev(opt, d) for d in PYTEST_DENIED_LONG):
                    raise Deny(f"`pytest {a}` is not allowed")
            elif a.startswith("-") and len(a) > 1:
                for ch in a[1:]:
                    if ch in PYTEST_DENIED_SHORT:
                        raise Deny(f"`pytest -{ch}` loads plugins or configuration")
                    if ch in PYTEST_VALUE_SHORT:
                        break

    def js_runner(self, name, args):
        for a in args:
            if a.split("=", 1)[0] in JS_OUTPUT_DENIED or a == "-O":
                raise Deny(f"`{name} {a}` writes files")
            if a.startswith("-") and not a.startswith("--") and "u" in a:
                raise Deny(f"`{name} {a}` updates snapshots")

    def npx(self, name, args):
        if args and args[0] in ("vitest", "jest", "mocha"):
            return self.js_runner(args[0], args[1:])
        if args[:2] == ["playwright", "test"]:
            return self.js_runner("playwright test", args[2:])
        raise Deny(f"`{name}` may run only vitest, jest, mocha or `playwright test`")

    def package_manager(self, name, args):
        if args[:1] in (["test"], ["t"]):
            rest = args[1:]
        elif args[:1] in (["run"], ["run-script"]) and len(args) > 1 and args[1].startswith("test"):
            rest = args[2:]
        elif name == "pnpm" and args[:1] == ["exec"]:
            return self.npx("pnpm exec", args[1:])
        else:
            raise Deny(f"`{name}` may run only a test script")
        if name == "npm":
            if "--" in rest:
                before, after = rest[:rest.index("--")], rest[rest.index("--") + 1:]
            else:
                before, after = rest, []
            for a in before:
                if a.startswith("-") and a not in NPM_ALLOWED_OPTIONS:
                    raise Deny(f"`npm {args[0]} {a}` is not allowed")
            return self.js_runner("npm", after)
        for a in rest:
            if a.split("=", 1)[0] in PKG_DENIED:
                raise Deny(f"`{name} {a}` is not allowed")
        self.js_runner(name, rest)

    def t_sed(self, args):
        scripts, positional, i, end = [], [], 0, False
        while i < len(args):
            a = args[i]
            i += 1
            if end or a == "-" or not a.startswith("-"):
                positional.append(a)
                continue
            if a == "--":
                end = True
                continue
            if a.startswith("--"):
                opt, eq, val = a.partition("=")
                if _abbrev(opt, "--in-place") or _abbrev(opt, "--file"):
                    raise Deny("`sed -i` edits files in place" if _abbrev(opt, "--in-place")
                               else "`sed -f` reads its script from a file")
                if _abbrev(opt, "--expression"):
                    if not eq:
                        val = args[i] if i < len(args) else ""
                        i += 1
                    scripts.append(val)
                elif _abbrev(opt, "--line-length"):
                    i += 0 if eq else 1
                elif not any(_abbrev(opt, f) for f in SED_LONG_FLAGS):
                    raise Deny(f"the sed option `{a}` is not allowed")
                continue
            j = 1
            while j < len(a):
                ch = a[j]
                if ch in "iI":
                    raise Deny("`sed -i` edits files in place")
                if ch == "f":
                    raise Deny("`sed -f` reads its script from a file")
                if ch in "el":
                    val = a[j + 1:]
                    if not val:
                        val = args[i] if i < len(args) else ""
                        i += 1
                    if ch == "e":
                        scripts.append(val)
                    break
                if ch not in "nErsuz":
                    raise Deny(f"the sed option `-{ch}` is not allowed")
                j += 1
        if not scripts and positional:
            scripts = [positional[0]]
        for s in scripts:
            if not (SED_PRINT_RE.fullmatch(s) or SED_SUBST_RE.fullmatch(s)):
                raise Deny(f"the sed script `{s}` is not a plain print, delete or substitute command")

    def t_awk(self, args):
        programs, positional, i = [], [], 0
        while i < len(args):
            a = args[i]
            if positional or a == "-" or not a.startswith("-"):
                positional.append(a)
                i += 1
            elif a == "--":
                positional.extend(args[i + 1:i + 2])
                i += 2
            elif a in ("-F", "-v"):
                i += 2
            elif a.startswith(("-F", "-v")):
                i += 1
            elif a in ("-e", "--source"):
                programs.append(args[i + 1] if i + 1 < len(args) else "")
                i += 2
            elif a.startswith("--source="):
                programs.append(a.split("=", 1)[1])
                i += 1
            else:
                raise Deny(f"`awk {a}` is not allowed; use an inline program only")
        if not programs and positional:
            programs = [positional[0]]
        for p in programs:
            if AWK_UNSAFE_RE.search(p):
                raise Deny("the awk program may not redirect, pipe, call `system` or load code")

    def t_find(self, args):
        for a in args:
            if a in FIND_DENIED:
                raise Deny(f"`find {a}` changes files or runs a command")

    def t_fd(self, args):
        for a in args:
            if a.startswith("--"):
                if a.split("=", 1)[0] in ("--exec", "--exec-batch"):
                    raise Deny(f"`fd {a}` runs a command")
            elif a.startswith("-") and ("x" in a or "X" in a):
                raise Deny(f"`fd {a}` runs a command")

    def t_rg(self, args):
        for a in args:
            if a.split("=", 1)[0] in ("--pre", "--hostname-bin"):
                raise Deny(f"`rg {a}` runs a command")

    def t_sort(self, args):
        for a in args:
            if a.startswith("--"):
                opt = a.split("=", 1)[0]
                if _abbrev(opt, "--output") or _abbrev(opt, "--compress-program"):
                    raise Deny(f"`sort {a}` writes a file or runs a command")
            elif a.startswith("-") and "o" in a:
                raise Deny("`sort -o` writes a file")

    def t_base64(self, args):
        for a in args:
            if a.startswith("--"):
                if _abbrev(a.split("=", 1)[0], "--output"):
                    raise Deny("`base64 --output` writes a file")
            elif a.startswith("-") and "o" in a:
                raise Deny("`base64 -o` writes a file")

    def t_file(self, args):
        for a in args:
            if a.startswith("--"):
                if _abbrev(a.split("=", 1)[0], "--compile"):
                    raise Deny("`file --compile` writes a file")
            elif a.startswith("-") and "C" in a:
                raise Deny("`file -C` writes a file")

    def t_tree(self, args):
        for a in args:
            if a.startswith("-o") or _abbrev(a.split("=", 1)[0], "--output"):
                raise Deny("`tree -o` writes a file")

    def count_positional(self, name, args, value_short, value_long=()):
        count, i, end = 0, 0, False
        while i < len(args):
            a = args[i]
            i += 1
            if end or a == "-" or not a.startswith("-"):
                count += 1
            elif a == "--":
                end = True
            elif a.startswith("--"):
                if a in value_long:
                    i += 1
            elif a[:2] in value_short and len(a) == 2:
                i += 1
        if count > 1:
            raise Deny(f"`{name}` with a second file argument writes that file")

    def t_uniq(self, args):
        self.count_positional("uniq", args, ("-f", "-s", "-w"), ("--skip-fields", "--skip-chars", "--check-chars"))

    def t_xxd(self, args):
        self.count_positional("xxd", args, ("-c", "-g", "-l", "-o", "-s", "-n", "-R"))

    def t_tee(self, args):
        targets, end = [], False
        for a in args:
            if end or a == "-" or not a.startswith("-"):
                targets.append(a)
            elif a == "--":
                end = True
            elif a not in ("--append", "--ignore-interrupts") and not re.fullmatch(r"-[aip]+", a):
                raise Deny(f"`tee {a}` is not allowed")
        for t in targets:
            if TARGET_UNSAFE_RE.search(t):
                raise Deny(f"the `tee` target `{t}` may not contain glob or brace characters")
            self.check_write_path(t, t)

    def t_xargs(self, args):
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("-0", "-r", "-t", "--null", "--no-run-if-empty", "--verbose"):
                i += 1
            elif a in ("-I", "-n", "-P", "-L"):
                i += 2
            elif re.match(r"-[InPL].", a):
                i += 1
            elif a == "--":
                i += 1
                break
            elif a.startswith("-"):
                raise Deny(f"`xargs {a}` is not allowed")
            else:
                break
        rest = args[i:]
        if rest and rest[0] not in XARGS_PLAIN:
            raise Deny(f"`xargs {rest[0]}` is not allowed; xargs may run only read-only tools")


def _git_branch(rest):
    i = 0
    while i < len(rest):
        a = rest[i]
        opt = a.split("=", 1)[0]
        if a in GIT_BRANCH_FLAGS or re.fullmatch(r"-[arvl]+", a) or opt == "--color":
            i += 1
        elif a in GIT_BRANCH_VALUE:
            i += 2
        elif opt in GIT_BRANCH_VALUE:
            i += 1
        else:
            return False
    return True


def _git_tag(rest):
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in ("-l", "--list") or re.fullmatch(r"-n[0-9]*", a):
            i += 1
        elif a in GIT_TAG_VALUE:
            i += 2
        elif a.split("=", 1)[0] in GIT_TAG_VALUE:
            i += 1
        else:
            return False
    return True


def _git_remote(rest):
    return rest in ([], ["-v"], ["--verbose"]) or rest[0] in ("get-url", "show")


def _git_config(rest):
    if not any(a in GIT_CONFIG_GET for a in rest):
        return False
    return not any(a.split("=", 1)[0].startswith(GIT_CONFIG_WRITE) for a in rest)


GIT_CONDITIONAL = {
    "branch": _git_branch,
    "tag": _git_tag,
    "remote": _git_remote,
    "config": _git_config,
    "stash": lambda rest: rest[:1] in (["list"], ["show"]),
    "worktree": lambda rest: rest[:1] == ["list"],
    "reflog": lambda rest: not rest or rest[0] == "show" or rest[0].startswith("-"),
    "notes": lambda rest: not rest or rest[0] in ("list", "show"),
}

BUILTINS = {
    "cd": _Guard.b_cd,
    "pushd": lambda g, extra, words: g.change_dir("pushd", extra, words),
    "popd": lambda g, extra, words: g.change_dir("popd", extra, words),
    "read": _Guard.b_read,
    "printf": _Guard.b_printf,
    "wait": _Guard.b_wait,
    "export": _Guard.b_export,
    "local": _Guard.b_export,
    "set": _Guard.b_set,
    "[[": _Guard.b_double_bracket,
    "test": _Guard.b_test,
    "[": _Guard.b_test,
    "command": _Guard.b_command,
}

TOOLS = {
    "git": _Guard.git,
    "sed": _Guard.t_sed,
    "awk": _Guard.t_awk,
    "find": _Guard.t_find,
    "fd": _Guard.t_fd,
    "rg": _Guard.t_rg,
    "sort": _Guard.t_sort,
    "base64": _Guard.t_base64,
    "file": _Guard.t_file,
    "tree": _Guard.t_tree,
    "uniq": _Guard.t_uniq,
    "xxd": _Guard.t_xxd,
    "tee": _Guard.t_tee,
    "xargs": _Guard.t_xargs,
}

