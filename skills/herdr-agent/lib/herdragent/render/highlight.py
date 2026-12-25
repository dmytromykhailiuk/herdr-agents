from __future__ import annotations

import html
import re

MAX_CHARS = 200_000
PLAIN_LABELS = frozenset({"text", "txt", "plain"})


def _words(text):
    return frozenset(text.split())


class Table:
    def __init__(self, *rules, flags=0):
        self.handlers = {f"r{i}": handler for i, (_, handler) in enumerate(rules)}
        self.search = re.compile(
            "|".join(f"(?P<r{i}>{pattern})" for i, (pattern, _) in enumerate(rules)),
            re.MULTILINE | flags,
        ).search


class Lexer:
    """One pass over the code. A handler is a token class or a function that returns one.

    Every rule must also match its unclosed form, so no position is ever scanned twice.
    """

    def __init__(self, code, table):
        self.code = code
        self.pos = 0
        self.start = 0
        self.stack = [(table, "")]
        self.prev = ""
        self.fresh = True
        self.keep = False
        self.follow = []
        self.heredoc = None
        self.wants_in = False
        self.tag = ""
        self.out = []

    @property
    def opener(self):
        return self.stack[-1][1]

    def push(self, table, opener=""):
        self.stack.append((table, opener))

    def pop(self):
        if len(self.stack) > 1:
            self.stack.pop()

    def close(self, opener):
        for depth in range(1, min(len(self.stack), 9)):
            if self.stack[-depth][1] == opener:
                del self.stack[-depth:]
                return

    def peek(self):
        end = _SPACE.match(self.code, self.pos).end()
        return self.code[end:end + 3]

    def gap(self, text):
        if not text:
            return
        self.out.append((None, text))
        words = text.split()
        if words:
            self.prev = words[-1][-3:]
            self.fresh = "\n" in text[len(text.rstrip()):]
        elif "\n" in text:
            self.fresh = True

    def run(self):
        code = self.code
        while self.pos < len(code):
            table = self.stack[-1][0]
            match = table.search(code, self.pos)
            if match is None:
                self.out.append((None, code[self.pos:]))
                break
            self.gap(code[self.pos:match.start()])
            self.start, self.pos = match.span()
            kind = table.handlers[match.lastgroup]
            if callable(kind):
                kind = kind(self, match.group())
            text = code[self.start:self.pos]
            if text:
                self.out.append((kind, text))
                if not self.keep and kind != "c":
                    self.prev = text
                    self.fresh = False
            self.keep = False
            for token in self.follow:
                self.out.append(token)
                self.pos += len(token[1])
            self.follow = []
        return self.out


_SPACE = re.compile(r"\s*")

DOUBLE = r'"(?:[^"\\\n]|\\(?:\r\n|[\s\S]))*"?'
SINGLE = r"'(?:[^'\\\n]|\\(?:\r\n|[\s\S]))*'?"
BLOCK_COMMENT = r"/\*[\s\S]*?(?:\*/|\Z)"
NUMBER = r"(?:0[xXbBoO][\da-fA-F_]+|(?:\d[\d_]*(?:\.\d[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?\d+)?)"

_CLOSERS = {")": "(", "]": "[", "}": "{"}


def _open(lx, text):
    lx.push(lx.stack[-1][0], text[-1])


def _close(lx, text):
    lx.close(_CLOSERS[text])


def _pop_string(lx, text):
    lx.pop()
    return "s"


def _pop_tag(lx, text):
    lx.pop()
    return "t"


def _pop_plain(lx, text):
    lx.pop()


JS_KEYWORDS = _words(
    "await break case catch class const continue debugger default delete do else enum export extends"
    " finally for function if implements import in instanceof let new return super switch this throw"
    " try typeof var void while with yield true false null undefined NaN Infinity"
)
JS_SOFT_KEYWORDS = _words(
    "abstract as asserts async declare from get global infer interface is keyof module namespace of"
    " override private protected public readonly satisfies set static type unique"
)
JS_TYPES = _words("any bigint boolean never number object string symbol unknown")
JS_BEFORE_REGEX = _words("return typeof case in of delete void throw new else do await yield instanceof")
JS_REGEX = re.compile(
    r"/(?:[^/\\\[\n]|\\[^\n]|\[(?:[^\]\\\n]|\\[^\n])*\]?)+(?P<end>/[A-Za-z]*)?"
)
JS_GENERIC_CALL = re.compile(r"<[\w\s,.|\[\]]{0,80}>\(")
JS_ARROW = re.compile(
    r"\s*=\s*(?:async\b\s*)?(?:function\b|\([^()]{0,200}\)\s*(?::[^=\n]{0,80})?=>|[\w$]+\s*=>)"
)
CONSTANT = re.compile(r"[A-Z][A-Z\d]*_[A-Z\d_]*")


def _js_slash(lx, text):
    prev = lx.prev
    allowed = (
        prev in JS_BEFORE_REGEX
        or prev.endswith("=>")
        or prev[-1:] in tuple("(,=:[!&|?{;*%~^")
    )
    match = JS_REGEX.match(lx.code, lx.start) if allowed else None
    if match is None:
        return None
    lx.pos = match.end()
    return "s" if match.group("end") else None


def _js_word(lx, word):
    prev, after = lx.prev, lx.peek()
    calls = after[:1] == "(" or (
        after[:1] == "<" and JS_GENERIC_CALL.match(lx.code, lx.pos) is not None
    )
    if prev.endswith(".") and not prev.endswith("..."):
        return "f" if calls else None
    if after[:1] == ":" or after[:2] == "?:":
        if word == "default":
            return "k"
        if lx.opener == "(":
            if prev[-1:] in ("(", ",", "."):
                return "v"
        elif prev[-1:] in ("{", ",", ";") or prev == "readonly" or (lx.fresh and prev[-1:] != "?"):
            return "a"
    if word in JS_KEYWORDS:
        return "k"
    if word in JS_SOFT_KEYWORDS and (after[:1].isalnum() or after[:1] in tuple("_$\"'`{[*")):
        return "k"
    if word == "async" and after[:1] == "(":
        return "k"
    if word in JS_TYPES and after[:1] not in tuple(":(.") and (
        prev[-1:] in tuple(":|&<,=") or prev in ("as", "is", "extends", "keyof")
    ):
        return "t"
    if CONSTANT.fullmatch(word):
        return None
    if word[0].isupper():
        return "t"
    if calls or (prev in ("const", "let", "var") and JS_ARROW.match(lx.code, lx.pos)):
        return "f"
    return None


def _js_template(lx, text):
    lx.push(JS_TEMPLATE)
    return "s"


def _js_open_expression(lx, text):
    lx.push(JS, "{")


def _js_tag(lx, text):
    lx.push(JS_TAG)
    return "t"


def _js_tag_word(lx, word):
    if word == "extends":
        return "k"
    return "t" if word[0].isupper() else "a"


JS = Table(
    (r"\A#![^\n]*|(?<!:)//[^\n]*|" + BLOCK_COMMENT, "c"),
    # An apostrophe right after a letter is JSX text such as "don't", not a string.
    (DOUBLE + r"|(?<!\w)" + SINGLE, "s"),
    (r"`", _js_template),
    (r"(?:(?<![\w$)\]])<|</)[A-Za-z][\w.:$-]*(?=/?>|\s|\Z)", _js_tag),
    (r"/", _js_slash),
    (r"@[A-Za-z_$][\w$.]*", "a"),
    (r"#?(?:[^\W\d]|\$)[\w$]*", _js_word),
    (NUMBER + "n?", "n"),
    (r"[(\[{]", _open),
    (r"[)\]}]", _close),
)
JS_TEMPLATE = Table(
    (r"`", _pop_string),
    (r"\$\{", _js_open_expression),
    (r"[^`\\$]+|\\[\s\S]|\$", "s"),
)
JS_TAG = Table(
    (r"//[^\n]*|" + BLOCK_COMMENT, "c"),
    (r'"[^"\n]*"?' + r"|'[^'\n]*'?", "s"),
    (r"/?>", _pop_tag),
    (r"[;)]", _pop_plain),
    (r"\{", _js_open_expression),
    (r"[^\W\d][\w.:$-]*", _js_tag_word),
)


PY_KEYWORDS = _words(
    "and as assert async await break class continue def del elif else except finally for from global"
    " if import in is lambda nonlocal not or pass raise return try while with yield True False None"
)
PY_TYPES = _words(
    "bool bytearray bytes complex dict float frozenset int list object set str tuple"
)


def _py_word(lx, word):
    prev, after = lx.prev, lx.peek()
    if prev.endswith(".") and not prev.endswith("..."):
        return "f" if after[:1] == "(" else None
    if prev == "def":
        return "f"
    if prev == "class":
        return "t"
    if word in PY_KEYWORDS:
        return "k"
    if word in ("match", "case", "type") and lx.fresh and (
        after[:1].isalnum() or after[:1] in tuple("_\"'")
    ):
        return "k"
    if lx.opener == "(" and prev[-1:] in ("(", ",", "*"):
        if after[:1] == ":" and after[:2] != ":=":
            return "v"
        if after[:1] == "=" and after[:2] != "==":
            return "a"
    if word in ("self", "cls"):
        return "v"
    if word in PY_TYPES:
        return "t"
    if CONSTANT.fullmatch(word):
        return None
    if word[0].isupper():
        return "t"
    return "f" if after[:1] == "(" else None


def _py_decorator(lx, text):
    if lx.fresh:
        return "a"
    lx.pos = lx.start + 1
    return None


PYTHON = Table(
    (r"#[^\n]*", "c"),
    (
        r"(?:[rRbBuUfFtT]{1,2})?(?:"
        r'"""(?:[^"\\]|\\[\s\S]|"(?!""))*(?:""")?'
        r"|'''(?:[^'\\]|\\[\s\S]|'(?!''))*(?:''')?"
        rf"|{DOUBLE}|{SINGLE})",
        "s",
    ),
    (r"@[^\W\d][\w.]*", _py_decorator),
    (r"[^\W\d]\w*", _py_word),
    (NUMBER + "[jJ]?", "n"),
    (r"[(\[{]", _open),
    (r"[)\]}]", _close),
)


SH_KEYWORDS = _words(
    "break case continue declare do done elif else esac eval exec exit export fi for function if"
    " local readonly return select set shift source then time trap typeset unset until while"
)
SH_BEFORE_COMMAND = _words("do elif else exec if then time until while")
SH_DECLARE = _words("declare export local readonly typeset")
SH_NAME = re.compile(r"[^\W\d]\w*")


def _sh_escape(lx, text):
    lx.keep = "\n" in text


def _sh_newline(lx, text):
    lx.keep = lx.fresh = True
    lx.wants_in = False
    if lx.heredoc:
        end = re.compile(rf"^[ \t]*{re.escape(lx.heredoc)}[ \t]*\r?$", re.MULTILINE).search(
            lx.code, lx.pos
        )
        lx.heredoc = None
        body = lx.code[lx.pos:end.end() if end else None]
        if body:
            lx.follow = [("s", body)]


def _sh_heredoc(lx, text):
    arithmetic = len(lx.stack) > 2 and lx.stack[-1][1] == lx.stack[-2][1] == "("
    if not arithmetic:
        lx.heredoc = text.lstrip("<- \t").strip("'\"\\")


def _sh_quote(lx, text):
    lx.push(SHELL_STRING)
    return "s"


def _sh_substitution(lx, text):
    lx.push(SHELL, "(")


def _sh_prompt(lx, text):
    if not lx.fresh:
        return None
    lx.keep = True
    return "c"


def _sh_word(lx, word):
    prev = lx.prev
    if word.isdigit():
        return "n"
    if prev in ("for", "select"):
        return "v"
    if prev == "function":
        return "f"
    after = lx.code[lx.pos:lx.pos + 2]
    command = (
        lx.fresh
        or prev in SH_BEFORE_COMMAND
        or (prev[-1:] in tuple("|&;({`!") and lx.code[lx.start - 1] != "{")
    )
    if (after[:1] == "=" or after == "+=") and SH_NAME.fullmatch(word):
        return "v" if command or prev in SH_DECLARE else None
    if word == "in" and lx.wants_in:
        lx.wants_in = False
        return "k"
    if not command or after[:1] == ")":
        return None
    if word in SH_KEYWORDS:
        lx.wants_in = word in ("for", "case", "select")
        return "k"
    return "f" if word[0].isalnum() or word[0] in "_./~" else None


SH_VARIABLE = r"\$(?:\{[^}\n]*\}?|\w+|[@*#?$!-])"

SHELL = Table(
    (r"(?:\A|(?<=[\s;|&(]))#[^\n]*", "c"),
    (r"\\(?:\r?\n|.)", _sh_escape),
    (r"\n", _sh_newline),
    (r"<<<", None),
    (r"<<-?[ \t]*(?:'\w+'|\"\w+\"|\\?[A-Za-z_]\w*)", _sh_heredoc),
    (r"(?<!\w)'[^']*'?", "s"),
    (r'"', _sh_quote),
    (r"\$\(", _sh_substitution),
    (SH_VARIABLE, "v"),
    (r"\$(?=[ \t])", _sh_prompt),
    (r"(?<=\s)--?[A-Za-z][\w-]*", "a"),
    (r"[\w./~@%+:,-]+", _sh_word),
    (r"\(", _open),
    (r"\)", _close),
)
SHELL_STRING = Table(
    (r'"', _pop_string),
    (r"\$\(", _sh_substitution),
    (SH_VARIABLE, "v"),
    (r'[^"\\$]+|\\[\s\S]|\$', "s"),
)


def _json_string(lx, text):
    return "a" if lx.peek()[:1] == ":" else "s"


JSON = Table(
    (r"//[^\n]*|" + BLOCK_COMMENT, "c"),
    (DOUBLE, _json_string),
    (r"\b(?:true|false|null)\b", "k"),
    (r"-?" + NUMBER, "n"),
    (r"\w+", None),
)


YAML_KEY = re.compile(r"[ \t]*:(?=\s|\Z)")
YAML_CONSTANTS = _words("true false null yes no on off ~")
YAML_NUMBER = re.compile(r"[-+]?" + NUMBER)
YAML_KEY_INDENT = re.compile(r" *(?:- +)*")


def _yaml_value(lx, text):
    if YAML_KEY.match(lx.code, lx.pos):
        return "a"
    if text.lower() in YAML_CONSTANTS:
        return "k"
    return "n" if YAML_NUMBER.fullmatch(text) else "s"


def _yaml_block(lx, text):
    line = lx.code.rfind("\n", 0, lx.start) + 1
    key = YAML_KEY_INDENT.match(lx.code, line).end()
    indent = key - line
    if key >= lx.start:
        indent = len(lx.code[line:key]) - len(lx.code[line:key].lstrip(" "))
    body = re.compile(
        rf"[^\n]*(?:\n(?:[ \t]*(?=\r?$)\r?| {{{indent + 1},}}[^\n]*))*", re.MULTILINE
    ).match(lx.code, lx.pos)
    if body.group():
        lx.follow = [("s", body.group())]
    return "k"


YAML = Table(
    (r"(?:^|(?<=\s))#[^\n]*", "c"),
    (r"^(?:---|\.\.\.)(?=\s|\Z)", None),
    (DOUBLE + r"|'(?:[^'\n]|'')*'?", _yaml_value),
    (r"[|>][+\-\d]*(?=[ \t]*(?:#[^\n]*)?\r?$)", _yaml_block),
    (r"[&*][\w.-]+", "v"),
    (r"![^\s,\[\]{}]*", "t"),
    (
        r"(?!-(?:\s|\Z))[^\s:#{}\[\],&*!'\"]"
        r"(?:[^\s:#{}\[\],]|:(?!\s|\Z)|(?<=\S)#|[ \t]+(?=[^\s:#{}\[\],]))*",
        _yaml_value,
    ),
)


SCRIPT_END = re.compile(r"</script", re.IGNORECASE)


def _html_tag(lx, text):
    lx.tag = text[1:].lower()
    lx.push(HTML_TAG)
    return "t"


def _html_attribute(lx, text):
    return "s" if lx.prev.endswith("=") else "a"


def _html_tag_end(lx, text):
    lx.pop()
    if text == ">" and lx.tag == "script":
        end = SCRIPT_END.search(lx.code, lx.pos)
        script = lx.code[lx.pos:end.start() if end else None]
        lx.follow = Lexer(script, JS).run()
    return "t"


HTML = Table(
    (r"<!--[\s\S]*?(?:-->|\Z)", "c"),
    (r"<!\[CDATA\[[\s\S]*?(?:\]\]>|\Z)", "s"),
    (r"<\?[\s\S]*?(?:\?>|\Z)|<![A-Za-z][^>]*>?", "k"),
    (r"</?[A-Za-z][\w.:-]*", _html_tag),
    (r"&(?:#\d{1,7}|#[xX][\da-fA-F]{1,6}|[A-Za-z]\w{1,31});", "n"),
)
HTML_TAG = Table(
    (r'"[^"]*"?' + r"|'[^']*'?", "s"),
    (r"/?>", _html_tag_end),
    (r"(?=<)", _pop_plain),
    (r"[^\s\"'<>/=]+", _html_attribute),
)


SQL_KEYWORDS = _words(
    "add all alter and any as asc begin between by cascade case check column commit conflict"
    " constraint create cross current_date current_time current_timestamp database default delete"
    " desc distinct do drop else end except exists explain false fetch filter first following for"
    " foreign from full function grant group having if ilike in index inner insert intersect into is"
    " join key last lateral left like limit materialized natural not nothing null nulls offset on or"
    " order outer over partition preceding primary recursive references rename replace returning"
    " revoke right rollback row rows schema select set table temporary then to transaction trigger"
    " true truncate unbounded union unique update using values view when where window with"
)
SQL_TYPES = _words(
    "bigint bigserial blob bool boolean bytea char date datetime decimal double float int integer"
    " interval json jsonb numeric real serial smallint text time timestamp timestamptz tinyint uuid"
    " varchar"
)


def _sql_word(lx, word):
    if lx.prev.endswith("."):
        return None
    lower = word.lower()
    after = lx.peek()[:1]
    if lower in ("left", "right", "replace") and after == "(":
        return "f"
    if lower in SQL_KEYWORDS:
        return "k"
    if lower in SQL_TYPES:
        return "t"
    return "f" if after == "(" and lx.prev.lower() not in ("into", "table") else None


SQL = Table(
    (r"--[^\n]*|" + BLOCK_COMMENT, "c"),
    (r"'(?:[^']|'')*'?" + r'|"[^"\n]*"?' + r"|`[^`\n]*`?", "s"),
    (r"(?<!:):[A-Za-z_]\w*|\$\d+|@{1,2}[A-Za-z_]\w*", "v"),
    (r"[^\W\d]\w*", _sql_word),
    (NUMBER, "n"),
)


def _lex(table):
    return lambda code: Lexer(code, table).run()


CONSOLE_PROMPT = re.compile(r"^[ \t]*\$[ \t]", re.MULTILINE)


def _console(code):
    if not CONSOLE_PROMPT.search(code):
        return Lexer(code, SHELL).run()
    chunks = []
    command = False
    for line in re.findall(r"[^\n]*\n|[^\n]+", code):
        prompt = CONSOLE_PROMPT.match(line) is not None
        if command and not prompt and chunks[-1][1][-1].rstrip("\r\n").endswith("\\"):
            chunks[-1][1].append(line)
            continue
        command = prompt
        chunks.append((command, [line]))
    tokens = []
    for is_command, lines in chunks:
        text = "".join(lines)
        tokens.extend(Lexer(text, SHELL).run() if is_command else [(None, text)])
    return tokens


DIFF_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
DIFF_META = re.compile(
    r"(?:diff |index |old mode |new mode |new file mode |deleted file mode |similarity index "
    r"|dissimilarity index |rename (?:from|to) |copy (?:from|to) |Binary files |GIT binary patch"
    r"|Index: |={10,}|\\ )"
)


def _diff(code):
    lines = re.findall(r"[^\n]*\n|[^\n]+", code)
    tokens = []
    old = new = 0
    header = False

    def starts(index, prefix):
        return index < len(lines) and lines[index].startswith(prefix)

    for i, line in enumerate(lines):
        inside = old > 0 or new > 0
        if line.startswith("--- ") and starts(i + 1, "+++ "):
            # Hunk counts tell a deleted "-- x" line from a header; in hand-edited diffs
            # the counts can be too big, so a pair followed by a new hunk is a header too.
            if not inside or (starts(i + 2, "@@") and (old, new) != (1, 1)):
                header, inside, old, new = True, False, 0, 0
        if line.startswith("@@"):
            counts = DIFF_HUNK.match(line)
            old, new = (int(n or 1) for n in counts.groups()) if counts else (0, 0)
            header = False
            kind = "h"
        elif DIFF_META.match(line):
            if not line.startswith("\\"):
                header = True
                old = new = 0
            kind = "c"
        elif header and not inside and line.startswith(("--- ", "+++ ")):
            header = line.startswith("--- ")
            kind = "c"
        elif line.startswith("+"):
            new -= 1
            kind = "i"
        elif line.startswith("-"):
            old -= 1
            kind = "d"
        else:
            old -= 1
            new -= 1
            kind = None
        tokens.append((kind, line))
    return tokens


LANGUAGES = {
    alias: lexer
    for aliases, lexer in (
        ("js jsx mjs cjs javascript ts tsx typescript", _lex(JS)),
        ("py python", _lex(PYTHON)),
        ("sh bash zsh shell", _lex(SHELL)),
        ("console", _console),
        ("json jsonc", _lex(JSON)),
        ("yaml yml", _lex(YAML)),
        ("html xml svg vue", _lex(HTML)),
        ("sql", _lex(SQL)),
        ("diff patch", _diff),
    )
    for alias in aliases.split()
}


def label(info: str) -> str:
    words = (info or "").split(maxsplit=1)
    if not words or words[0].lower() in PLAIN_LABELS:
        return ""
    return words[0]


def _render(tokens):
    parts = []
    current = None
    for kind, text in tokens:
        if kind != current:
            if current:
                parts.append("</span>")
            if kind:
                parts.append(f'<span class="tk-{kind}">')
            current = kind
        parts.append(html.escape(text, quote=False))
    if current:
        parts.append("</span>")
    return "".join(parts)


def highlight(code: str, lang: str) -> str:
    lexer = LANGUAGES.get(label(lang).lower())
    if lexer is None or len(code) > MAX_CHARS:
        return html.escape(code, quote=False)
    return _render(lexer(code))
