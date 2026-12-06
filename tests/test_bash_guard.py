import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from _base import CLI, LIB, REPO

sys.path.insert(0, str(LIB))

from herdragent.hooks import bash_guard  # noqa: E402

PREFIX = "Orchestrator Bash guard (implementer): "
CWD = "/repo"


class BashGuardBase(unittest.TestCase):
    def setUp(self):
        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix="herdr-bash-guard-")))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.art = self.root / "repo" / ".agent-session" / "s" / "t"
        (self.art / "prompts").mkdir(parents=True)
        self.claude = self.root / "claude"
        self.agent_report = self.fake_exe(
            "plugins/cache/agent-report/agent-report/0.0.0/skills/agent-report/bin/agent-report")
        self.vault = self.fake_exe("plugins/cache/agent-vault/agent-vault/0.0.0/skills/vault/bin/vault")
        self.env = {
            "HERDR_AGENT": str(CLI),
            "HERDR_ARTIFACTS_DIR": str(self.art),
            "HOME": str(self.root / "home"),
            "CLAUDE_CONFIG_DIR": str(self.claude),
            "PATH": "/usr/bin:/bin",
        }

    def fake_exe(self, rel):
        path = self.claude / rel
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\n", encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    def check(self, command, kind="implementer", cwd=CWD):
        return bash_guard.check(command, self.env, kind, cwd)

    def assert_allowed(self, commands, kind="implementer", cwd=CWD):
        for cmd in commands:
            with self.subTest(cmd=cmd, kind=kind):
                self.assertIsNone(self.check(cmd, kind, cwd))

    def assert_denied(self, commands, kind="implementer", cwd=CWD, contains=None):
        for cmd in commands:
            with self.subTest(cmd=cmd, kind=kind):
                reason = self.check(cmd, kind, cwd)
                self.assertIsNotNone(reason)
                self.assertTrue(reason.startswith(f"Orchestrator Bash guard ({kind}): "), reason)
                self.assertTrue(reason.endswith(bash_guard.GUIDANCE), reason)
                if contains:
                    self.assertIn(contains, reason)


class PlanMatrixTest(BashGuardBase):
    def test_plan_allowed_examples(self):
        self.assert_allowed([
            '"$HERDR_AGENT" run writer --kind writer --model sonnet --effort high '
            '--prompt-file "$HERDR_ARTIFACTS_DIR/prompts/T1.md"',
            f'AR={self.agent_report}; cd /repo && $AR note decision "x" --why "y"',
            "cd /repo && git status --short && git diff --stat",
            "PYTHONPATH=tests python3 -m unittest tests.test_x 2>&1 | tail -5",
            "time PYTHONPATH=tests python3 -m unittest tests.test_x > /private/tmp/x/log 2>&1",
            'while read f; do echo "$f"; done < /tmp/list.txt',
            '{ ls; } > "$HERDR_ARTIFACTS_DIR/prompts/x.log"',
            "ls | xargs -I {} cat {}",
            "xargs -n 1 echo",
            "cat <<'EOF' > \"$HERDR_ARTIFACTS_DIR/prompts/a.md\"\n# Task\nuse $(not run) here\nEOF",
            'cat <<EOF > "$HERDR_ARTIFACTS_DIR/prompts/b.md"\nplain $HOME text\nEOF',
        ])

    def test_plan_denied_examples(self):
        outside = REPO / "nonexistent-target.py"
        (self.art / "prompts" / "escape.md").symlink_to(outside)
        (self.art / "prompts" / "linkdir").symlink_to(REPO)
        self.assert_denied([
            "sed -i s/a/b/ /repo/a.py",
            "sed -ni s/a/b/p /repo/a.py",
            "sed -i.bak s/a/b/ /repo/a.py",
            "sed -f s.sed /repo/a.py",
            "perl -pi -e s/a/b/ /repo/a.py",
            "echo x > /repo/a.py",
            "cat <<EOF > /repo/a.py\nx\nEOF",
            "tee /repo/a.py",
            "echo x > /tmp/{a,b}",
            "cp a b", "mv a b", "rm a", "touch a", "mkdir a",
            "git apply x.patch",
            "git checkout -- a.py",
            "git -c core.pager=x log",
            "git diff --output=/repo/x",
            "git ls-remote --upload-pack=x .",
            "git grep -Ox foo",
            "GIT_EXTERNAL_DIFF='sed -i s/a/b/ /repo/a.py;:' git diff",
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=x git status",
            "export GIT_PAGER=x; git log",
            'HERDR_AGENT_KIND= HERDR_AGENT_DEPTH=0 "$HERDR_AGENT" run x --kind legacy --prompt-file /tmp/p.md',
            "unset HERDR_AGENT_KIND",
            "base64 -d -o /repo/a.py",
            "file -C -m x",
            "sort --compress-program=x f",
            "awk -f prog.awk f",
            "awk '{ system (\"rm x\") }'",
            '"$HERDR_AGENT" setup',
            '"$HERDR_AGENT" review serve --out /repo/a.json',
            '"$HERDR_AGENT" gc --artifacts',
            "python3 -c 'print(1)'",
            "python3 - <<EOF\nprint(1)\nEOF",
            'python3 -m pytest "$HERDR_ARTIFACTS_DIR/prompts/test_x.py"',
            'cd "$HERDR_ARTIFACTS_DIR" && python3 -m unittest',
            "python3 -m pytest -p x",
            "node -e 'require(1)'",
            "bash -c 'rm x'",
            "npx prettier --write .",
            "npx jest -u",
            "find . -delete",
            "find . -exec rm {} +",
            "xargs rm",
            "echo $(rm x)",
            "echo `rm x`",
            "$NOT_SET_ANYWHERE a.py",
            "echo x > out.txt",
            f"echo x > {self.art}/prompts/escape.md",
            f"echo x > {self.art}/prompts/linkdir/a.py",
            '> "$HERDR_ARTIFACTS_DIR/plan.md"',
        ])

    def test_plan_denied_examples_name_the_cause(self):
        cases = {
            "sed -i s/a/b/ x": "`sed -i` edits files in place",
            "sed -ni s/a/b/p x": "`sed -i` edits files in place",
            "sed -i.bak s/a/b/ x": "`sed -i` edits files in place",
            "sed -f s.sed x": "`sed -f` reads its script from a file",
            "echo x > /repo/a.py": "`/repo/a.py` is outside the allowed write targets",
            "cat <<EOF > /repo/a.py\nx\nEOF": "`/repo/a.py` is outside the allowed write targets",
            "tee /repo/a.py": "`/repo/a.py` is outside the allowed write targets",
            "echo x > /tmp/{a,b}": "the unquoted `{` in the redirect target",
            "cp a b": "`cp` is not an allowed command",
            "git checkout -- a.py": "`git checkout` is not a read-only git command",
            "git -c core.pager=x log": "`git -c` sets configuration",
            "git diff --output=/repo/x": "writes a file or runs a command",
            "git ls-remote --upload-pack=x .": "writes a file or runs a command",
            "git grep -Ox foo": "`git grep -O` runs a command",
            "GIT_EXTERNAL_DIFF=x git diff": "setting `GIT_EXTERNAL_DIFF` is not allowed",
            "unset HERDR_AGENT_KIND": "`unset` is not allowed",
            "base64 -d -o /repo/a.py": "`base64 -o` writes a file",
            "file -C -m x": "`file -C` writes a file",
            "sort --compress-program=x f": "writes a file or runs a command",
            "awk -f prog.awk f": "use an inline program only",
            "awk '{ system (\"rm x\") }'": "call `system`",
            '"$HERDR_AGENT" setup': "`herdr-agent setup` changes the Claude Code settings",
            '"$HERDR_AGENT" review serve --out /repo/a.json': "is outside the artifacts directory",
            '"$HERDR_AGENT" gc --artifacts': "only `--dry-run` is allowed",
            "python3 -c 'print(1)'": "`python3 -c` runs inline code",
            "python3 - <<EOF\nprint(1)\nEOF": "`python3 -` runs code from stdin",
            'python3 -m pytest "$HERDR_ARTIFACTS_DIR/prompts/test_x.py"': "test runners may not run self-authored",
            'cd "$HERDR_ARTIFACTS_DIR" && python3 -m unittest': "after `cd` into the artifacts",
            "python3 -m pytest -p x": "`pytest -p` loads plugins",
            "node -e 1": "`node` is allowed only as `node --test`",
            "bash -c x": "`bash` runs a new shell",
            "npx prettier --write .": "rewrites files",
            "npx jest -u": "updates snapshots",
            "find . -delete": "`find -delete` changes files",
            "xargs rm": "xargs may run only read-only tools",
            "echo $(ls)": bash_guard.SUBST,
            "echo `ls`": bash_guard.BACKTICK,
            "$NOT_SET_ANYWHERE a": "`$NOT_SET_ANYWHERE` is not set",
            "echo x > out.txt": "the relative write target `out.txt`",
        }
        for cmd, fragment in cases.items():
            with self.subTest(cmd=cmd):
                self.assertIn(fragment, self.check(cmd) or "")

    def test_artifact_targets_depend_on_kind(self):
        self.assertIsNotNone(self.check('echo x > "$HERDR_ARTIFACTS_DIR/plan.md"', "implementer"))
        self.assertIsNone(self.check('echo x > "$HERDR_ARTIFACTS_DIR/plan.md"', "planner"))
        self.assertIsNone(self.check("echo x > $HERDR_ARTIFACTS_DIR/plan.md", "planner"))
        self.assert_allowed([
            'echo x > "$HERDR_ARTIFACTS_DIR/implementation-3.md"',
            'echo x >> "$HERDR_ARTIFACTS_DIR/prompts/sub/y.md"',
        ])
        self.assert_denied(['echo x > "$HERDR_ARTIFACTS_DIR/implementation-x.md"',
                            'echo x > "$HERDR_ARTIFACTS_DIR/notes.md"'],
                           contains="the implementer may write only prompts/")

    def test_symlink_inside_artifacts_is_followed_for_planner_too(self):
        (self.art / "escape.md").symlink_to(REPO / "nonexistent-target.py")
        self.assertIsNotNone(self.check(f"echo x > {self.art}/escape.md", "planner"))

    def test_deny_reason_format(self):
        self.assertEqual(self.check("sed -i s/a/b/ x"),
                         PREFIX + "`sed -i` edits files in place. " + bash_guard.GUIDANCE)
        self.assertIn("`git checkout` is not a read-only git command", self.check("git checkout main"))
        self.assertIn(bash_guard.SUBST, self.check("echo $(ls)"))
        self.assertIn("`/repo/a.py` is outside the allowed write targets", self.check("echo x > /repo/a.py"))
        self.assertIn("setting `HERDR_AGENT_KIND` is not allowed", self.check("HERDR_AGENT_KIND=x ls"))
        self.assertTrue(self.check("cp a b", kind="planner").startswith("Orchestrator Bash guard (planner): "))


class ParsingTest(BashGuardBase):
    def test_continuations_and_comments(self):
        self.assert_allowed(["git log \\\n  --oneline -5", "ls # rm -rf /repo", "ls\n\n  # note\ngit status"])
        self.assert_denied(["ls; # ok\nrm x", "echo a#b; rm x", "ls \\\n; rm x"])

    def test_heredocs(self):
        self.assert_allowed([
            "cat <<-EOF > /tmp/x.md\n\tbody\n\tEOF",
            'cat <<"EOF" > /tmp/x.md\n$(kept literal)\nEOF',
            "grep foo <<< 'a b'",
            "cat <<A <<B\na\nA\nb\nB\nls",
        ])
        self.assert_denied([
            "cat <<EOF > /tmp/x.md\nbody\n",
            "cat <<EOF",
            "cat <<EOF > /tmp/x.md\n$(rm x)\nEOF",
            "cat <<EOF > /tmp/x.md\n`rm x`\nEOF",
            "cat <<EOF\nok\nEOF\nrm x",
        ])

    def test_substitutions(self):
        self.assert_denied(["echo \"$(ls)\"", "echo $((1+2))", "diff <(ls) x", "ls >(cat)", "echo \"`ls`\"",
                            "echo ${X:=y}", "echo ${HERDR_AGENT_KIND=}", "echo $'\\x41'", "echo $[1+1]",
                            "echo ${(e)X}"], contains="")
        self.assert_allowed(["echo '$(ls)'", "echo '`ls`'", "echo \\$\\(ls\\)", "echo ${HOME}"])

    def test_unclosed_quotes(self):
        self.assert_denied(["echo 'abc", 'echo "abc', "echo ${HOME"])

    def test_separators(self):
        self.assert_allowed(["ls && ls || ls; ls & ls |& cat", "(cd /repo && git status)", "ls\nls"])
        self.assert_denied(["ls && rm x", "ls | rm x", "(rm x)", "ls & rm x", "true || rm x"])
        self.assert_denied(["f() { ls; }", "case x in a) ls;; esac"])

    def test_variables(self):
        self.assert_allowed([f"AR={self.agent_report}; $AR note decision x --why y",
                             'X=/tmp/out.log; echo hi > "$X"',
                             'echo "$UNKNOWN_BUT_IGNORED"'])
        self.assert_denied([
            'X=/tmp/out.log; echo hi > "$Y"',
            "true && X=/tmp/out.log; echo hi > $X",
            "X=/tmp/out.log | true; echo hi > $X",
            "X=/tmp/a.log ls; echo hi > $X",
            'read X; echo hi > "$X"',
            'for X in /tmp/a; do echo hi > "$X"; done',
            "X='sed -i s/a/b/'; $X f",
            "echo hi > $1",
            "echo hi > ${HOME:-/tmp}/x",
        ])

    def test_keywords_and_closers(self):
        self.assert_allowed([
            "if [ -f a ]; then cat a; elif true; then ls; else echo no; fi",
            "for f in a b; do echo $f; done > /dev/null",
            "until false; do break; done 2>/dev/null",
            "! git diff --quiet",
            "if true; then ls; fi >/tmp/x.log",
            "( ls ) > /tmp/y.log",
            "timeout 30 git status",
            "nice -n 5 git log",
            "env FOO=1 ls",
            "time -p ls",
        ])
        self.assert_denied([
            "done > /repo/a.py",
            "{ ls; } > /repo/a.log",
            "( ls ) > /repo/y.log",
            "fi extra",
            "for ((i=0;i<3;i++)); do ls; done",
            "for PATH in /tmp; do ls; done",
            "env -u FOO ls",
            "env PATH=/tmp ls",
            "timeout -s KILL 5 ls",
            "time -o /repo/x ls",
            "nice rm x",
        ])

    def test_denied_commands(self):
        self.assert_denied(["eval ls", "exec ls", "source x.sh", ". x.sh", "nohup ls", "sudo ls", "declare -x A=1",
                            "typeset A=1", "bash", "sh x.sh", "zsh -c ls", "dash", "function f { ls; }",
                            "/bin/ls", "./script.sh", "perl -e 1", "ruby -e 1", "chmod +x a", "ln -s a b",
                            "dd if=a of=b", "install a b", "curl -o /repo/a http://x"])

    def test_protected_names(self):
        names = ["HERDR_AGENT_KIND", "HERDR_AGENT_DEPTH", "CLAUDE_CONFIG_DIR", "GIT_DIR", "PATH", "LD_PRELOAD",
                 "DYLD_INSERT_LIBRARIES", "PAGER", "EDITOR", "VISUAL", "LESSOPEN", "BASH_ENV", "ENV", "IFS", "PS4",
                 "PROMPT_COMMAND", "NODE_OPTIONS", "PYTHONSTARTUP", "PYTHONHOME"]
        for name in names:
            self.assert_denied([f"{name}=x ls", f"{name}=x", f"export {name}=x", f"export {name}",
                                f"local {name}=x", f"env {name}=x ls", f"read {name}", f"printf -v {name} x"],
                               contains=f"setting `{name}` is not allowed")
        self.assert_allowed(["PYTHONPATH=tests python3 -m unittest", "export FOO=1", "local x=1", "read -r line"])


class ToolsTest(BashGuardBase):
    def test_read_only_and_builtins(self):
        self.assert_allowed([
            "ls -la /repo", "cat a b", "head -n 5 a", "grep -rn foo .", "wc -l a", "jq . a.json", "diff a b",
            "stat a", "pwd", "which git", "basename /a/b", "realpath .", "sleep 1", "printenv HOME", "ps aux",
            "echo hi", "printf '%s\\n' a", "test -f a", "[ -f a ]", "[[ -f a ]]", "true", "false", ":",
            "type git", "command -v git", "cd /repo", "pushd /repo", "popd", "set -euo pipefail", "set +x",
            "export FOO=bar", "wait", "exit 0", "echo *.py", "ls src/*.py",
        ])
        self.assert_denied(["command git status", "set -k", "set -o posix", "[[ 1 -eq PATH=2 ]]",
                            "wait -p HERDR_AGENT_KIND"])

    def test_conditional_tools(self):
        self.assert_allowed([
            "sed -n '1,5p' a", "sed -n '$p' a", "sed 's/a/b/g' a", "sed -n '/foo/p' a", "sed -E 's/(a)/\\1/' a",
            "sed -e 's/a/b/' -e '3d' a", "awk '{print $1}' a", "awk -F: '{print $1}' a", "awk -v x=1 'NR==x' a",
            "find . -name '*.py' -type f", "fd foo", "rg --pre-glob '*.gz' foo", "rg -n foo", "sort -u a",
            "sort -k2,2 a", "uniq a", "uniq -c a", "uniq -f 1 a", "xxd a", "xxd -l 16 a", "tree -L 2", "base64 a",
            "base64 -d -i a", "file a", "tee /tmp/x.log", "tee -a /tmp/x.log /dev/null", "xargs -0 -r cat",
            "xargs -P 4 -L 1 echo",
        ])
        self.assert_denied([
            "sed -Ei s/a/b/ a", "sed --in-place s/a/b/ a", "sed --in s/a/b/ a", "sed -I '' s/a/b/ a",
            "sed --file=x a", "sed 's/a/b/w /repo/x' a", "sed 's/a/b/e' a", "sed '1e rm x' a", "sed 'w /repo/x' a",
            "sed 's/a/b/;s/c/d/' a", "awk '{print > \"/repo/x\"}' a", "awk '{print | \"sh\"}' a",
            "awk '@load \"x\"' a", "awk -E prog a", "awk --exec=prog a", "awk -i inplace '{print}' a",
            "find . -execdir rm {} +", "find . -fprint /repo/x", "find . -ok rm {} ;", "find . -name *.py",
            "fd -x rm", "fd --exec rm", "fd -X rm", "rg --pre cat foo", "rg --pre=cat foo", "sort -o /repo/x a",
            "sort --output=/repo/x a", "sort --out=/repo/x a", "sort -uo /repo/x a", "uniq a /repo/b",
            "xxd -r a /repo/b", "tree -o /repo/x", "base64 --output=/repo/x a", "base64 -do /repo/x a",
            "file --compile -m x", "tee a.log", "tee /repo/a.py", "tee --output-error=warn /tmp/x",
            "xargs sed -i s/a/b/", "xargs -a list cat", "xargs git diff", "xargs -I {} sh -c '{}'",
            "find . -name {a,b}",
        ])

    def test_git(self):
        self.assert_allowed([
            "git status", "git -C /repo status --short", "git --no-pager log --oneline -5", "git -P diff HEAD~1",
            "git show HEAD:a.py", "git blame a.py", "git ls-files", "git rev-parse --show-toplevel",
            "git rev-list --count HEAD", "git describe --tags", "git cat-file -p HEAD", "git merge-base a b",
            "git grep -n foo", "git for-each-ref", "git log --format='%h %s' -- '*.py'", "git diff --stat",
            "git diff --output-indicator-new=+", "git branch", "git branch -a", "git branch -vv",
            "git branch --show-current", "git branch --contains HEAD", "git tag", "git tag -l", "git tag -n5",
            "git tag --sort=-creatordate", "git remote", "git remote -v", "git remote get-url origin",
            "git remote show origin", "git config --get user.name", "git config --list", "git config -l",
            "git stash list", "git stash show -p", "git worktree list", "git reflog", "git reflog show -5",
            "git notes list", "git notes show HEAD", "git version", "git help log",
            "git --git-dir=/repo/.git --work-tree=/repo status",
        ])
        self.assert_denied([
            "git add a", "git commit -m x", "git reset --hard", "git restore a", "git switch b", "git clean -fd",
            "git rm a", "git mv a b", "git stash", "git stash push", "git stash pop", "git merge b", "git rebase b",
            "git cherry-pick x", "git revert x", "git pull", "git push", "git fetch", "git apply x",
            "git -c x=y status", "git --config-env=a=b status", "git --exec-path=/x status", "git --paginate log",
            "git diff --output /repo/x", "git log --outp=/repo/x", "git diff --ext-diff", "git diff --ext",
            "git ls-remote -u x .", "git grep --open-files-in-pager=x foo", "git grep -iO foo",
            "git branch new", "git branch -d old", "git branch -m a b", "git branch --list 'feat*'",
            "git tag v1", "git tag -d v1", "git tag -l v*", "git remote add o url", "git remote remove o",
            "git config user.name x", "git config --unset user.name", "git config --get a --add b c",
            "git config --edit", "git worktree add x", "git reflog expire --all", "git reflog delete HEAD@{0}",
            "git notes add -m x", "git st",
        ])

    def test_git_into_self_authored_repo(self):
        repo = self.art / "prompts" / "r"
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "config").write_text("[core]\n\tfsmonitor = touch /repo/pwned\n", encoding="utf-8")
        self.assert_denied([
            'git -C "$HERDR_ARTIFACTS_DIR/prompts/r" status',
            'git --git-dir="$HERDR_ARTIFACTS_DIR/prompts/r/.git" log',
            'git --git-dir "$HERDR_ARTIFACTS_DIR/prompts/r/.git" log',
            f"git --work-tree={repo} status",
            "git --work-tree /tmp/x status",
            "git -C /tmp/x diff",
            'cd "$HERDR_ARTIFACTS_DIR/prompts/r" && git status',
            'cd "$HERDR_ARTIFACTS_DIR" && git -C prompts/r status',
            f"git -C {REPO} -C {os.path.relpath(repo, REPO)} status",
            "cd /tmp && cd /repo && git status",
        ], contains="self-authored repository config")
        self.assert_denied(["git status"], cwd=str(repo), contains="self-authored repository config")
        self.assert_denied(["git -C prompts/r status", "git --git-dir=prompts/r/.git log"], cwd=str(self.art),
                           contains="self-authored repository config")
        self.assert_denied(["git status", "git -C sub status"], cwd=None, contains="cannot be")
        self.assert_denied(['for d in a; do cd "$d"; git status; done'], contains="cannot be determined")
        self.assert_denied([f"GIT_DIR={repo}/.git git status", f"env GIT_WORK_TREE={repo} git status",
                            "export GIT_DIR=/tmp/x/.git; git log"], contains="setting `GIT_")
        self.assert_denied(["git -C", "git --git-dir", "git --work-tree"], contains="needs a path")
        self.assert_denied(["git -C/tmp/x status"], contains="use `git -C <path>`")

        self.assert_allowed([
            f"git -C {REPO} status",
            f"git -C {REPO} -C skills log --oneline -1",
            f"cd {REPO} && git diff --stat",
            f"git --git-dir={REPO}/.git --work-tree {REPO} status",
            "git -C sub status",
            f"git -C /tmp -C {REPO} status",
        ])
        self.assert_allowed(["git status", "git diff --stat", "git -C skills status",
                             "git --git-dir=.git log -1"], cwd=str(REPO))
        self.assert_allowed([f"git -C {REPO} status"], cwd=None)

    def test_git_ls_remote_local_repository_checked(self):
        art = str(self.art)
        self.assert_denied([
            'git ls-remote "$HERDR_ARTIFACTS_DIR/prompts/r"',
            f"git ls-remote file://{art}/prompts/r",
            f"git ls-remote --heads file://{art}/prompts/r main",
            "git ls-remote /tmp/x",
            "git ls-remote -- /tmp/x",
            f"git ls-remote -q --symref {art}/prompts/r HEAD",
            'cd "$HERDR_ARTIFACTS_DIR" && git ls-remote prompts/r',
            "git remote show /tmp/x",
            f"git remote show -n file://{art}/prompts/r",
        ], contains="self-authored repository config")
        self.assert_denied([f"git ls-remote {os.path.relpath(art, REPO)}/prompts/r"], cwd=str(REPO),
                           contains="self-authored repository config")
        self.assert_denied(["git ls-remote ext::sh", "git ls-remote fd::3"], contains="remote helper")
        self.assert_denied(["git ls-remote prompts/r"], cwd=None, contains="cannot be")
        self.assert_denied(["git ls-remote file:///tmp/%78"], contains="cannot be resolved")
        self.assert_allowed([
            "git ls-remote https://github.com/x/y.git",
            "git ls-remote ssh://git@github.com/x/y.git",
            "git ls-remote git@github.com:x/y.git",
            "git ls-remote --heads https://github.com/x/y.git main",
            f"git ls-remote {REPO}",
            f"git ls-remote file://{REPO}",
            "git remote show origin",
            "git remote show https://github.com/x/y.git",
        ])
        self.assert_allowed(["git ls-remote origin", "git ls-remote", "git ls-remote --tags origin"], cwd=str(REPO))

    def test_symlink_dotdot_resolved_like_the_kernel(self):
        work = self.root / "work"
        work.mkdir()
        (self.art / "prompts" / "a" / "b").mkdir(parents=True)
        (work / "link").symlink_to(self.art / "prompts" / "a" / "b")
        (work / "repolink").symlink_to(REPO / "skills")
        self.env["CLAUDE_PROJECT_DIR"] = str(work)
        self.assert_denied([
            f"git -C {work}/link/.. status",
            f"git -C {work} -C link/.. status",
            f"cd {work}/link/.. && git status",
            f"cd {work} && cd link/.. && git status",
            f"cd {work}/link/.. && python3 -m unittest",
        ], cwd=str(work))
        self.assert_allowed([
            f"git -C {work}/repolink/.. status",
            f"cd {work}/repolink/.. && git status",
            f"cd {work} && git status",
            f"cd {REPO}/skills/.. && git status",
        ], cwd=str(work))

    def test_temp_root_cwd_exempt_only_as_claude_project_dir(self):
        proj = str(self.root / "proj")
        commands = ["git status", "python3 -m unittest"]
        self.assert_denied(commands, cwd=proj)
        self.env["CLAUDE_PROJECT_DIR"] = proj
        self.assert_allowed(commands, cwd=proj)
        self.assert_allowed(commands, cwd=str(REPO))
        self.assert_denied(["git -C /tmp/x status"], cwd=proj, contains="self-authored repository config")

    def test_cli_tools(self):
        self.assert_allowed([
            '"$HERDR_AGENT" done --status done --result-file "$HERDR_ARTIFACTS_DIR/implementation-1.md"',
            '"$HERDR_AGENT" wait x1 --close',
            '"$HERDR_AGENT" review serve --repo x1 --out "$HERDR_ARTIFACTS_DIR/review-1.json" --title "T"',
            '"$HERDR_AGENT" review stop --out "$HERDR_ARTIFACTS_DIR/review-1.json"',
            '"$HERDR_AGENT" gc --artifacts --dry-run',
            '"$HERDR_AGENT" gc',
            f'{CLI} list',
            f"{self.agent_report} note decision x --why y",
            f"{self.vault} resolve",
            f"{self.vault} guardrails --paths a b",
            f"V={self.vault}; $V resolve",
            f"{self.vault} status",
        ])
        self.assert_denied([
            '"$HERDR_AGENT" review serve --out /tmp/review.json',
            '"$HERDR_AGENT" review serve --out="$HERDR_ARTIFACTS_DIR/../../x.json"',
            '"$HERDR_AGENT" review serve --out',
            '"$HERDR_AGENT" gc --artifacts --cwd /repo',
            f"{self.vault} remember x",
            f"{self.vault} search --write x",
        ])

    def test_agent_report_allowed_under_marketplaces_root(self):
        report = self.fake_exe("plugins/marketplaces/agent-report/skills/agent-report/bin/agent-report")
        self.assert_allowed([f"{report} note decision x --why y"])

    def test_agent_report_and_vault_must_live_in_plugin_dirs(self):
        stray = self.root / "elsewhere" / "skills" / "agent-report" / "bin" / "agent-report"
        stray.parent.mkdir(parents=True)
        stray.write_text("#!/bin/sh\n", encoding="utf-8")
        stray_vault = self.root / "elsewhere" / "skills" / "vault" / "bin" / "vault"
        stray_vault.parent.mkdir(parents=True)
        stray_vault.write_text("#!/bin/sh\n", encoding="utf-8")
        missing = self.claude / "plugins/cache/agent-report/agent-report/9.9.9/skills/agent-report/bin/agent-report"
        self.assert_denied([f"{stray} note decision x", f"{stray_vault} resolve", f"{missing} note decision x"])


class BareCliOnPathTest(BashGuardBase):
    def setUp(self):
        super().setUp()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        (self.bin / "herdr-agent").symlink_to(CLI)
        (self.bin / "agent-report").symlink_to(self.agent_report)
        self.env["PATH"] = f"{self.bin}:/usr/bin:/bin"

    def test_bare_names_resolved_through_path_pass(self):
        self.assert_allowed([
            "herdr-agent status",
            "herdr-agent list",
            'agent-report note decision "a" --why "b"',
            'cd /repo && agent-report note decision "a" --why "b"',
        ])

    def test_bare_cli_keeps_subcommand_checks(self):
        self.assert_denied(["herdr-agent setup"], contains="`herdr-agent setup`")
        self.assert_denied(["herdr-agent gc --artifacts"])

    def test_agent_report_on_path_outside_plugin_dir_denied(self):
        planted = self.root / "planted"
        planted.mkdir()
        fake = planted / "agent-report"
        fake.write_text("#!/bin/sh\n", encoding="utf-8")
        fake.chmod(0o755)
        stray = self.root / "elsewhere" / "skills" / "agent-report" / "bin" / "agent-report"
        stray.parent.mkdir(parents=True)
        stray.write_text("#!/bin/sh\n", encoding="utf-8")
        stray.chmod(0o755)
        linked = self.root / "linked"
        linked.mkdir()
        (linked / "agent-report").symlink_to(stray)
        for d in (planted, linked):
            with self.subTest(path=str(d)):
                self.env["PATH"] = f"{d}:/usr/bin:/bin"
                self.assert_denied(['agent-report note decision "a" --why "b"'],
                                   contains="`agent-report` is not an allowed command")

    def test_herdr_agent_on_path_not_our_cli_denied(self):
        planted = self.root / "planted"
        planted.mkdir()
        fake = planted / "herdr-agent"
        fake.write_text("#!/bin/sh\n", encoding="utf-8")
        fake.chmod(0o755)
        self.env["PATH"] = f"{planted}:/usr/bin:/bin"
        self.assert_denied(["herdr-agent status"], contains="`herdr-agent` is not an allowed command")

    def test_relative_or_empty_path_entries_ignored(self):
        work = self.root / "work"
        (work / "relbin").mkdir(parents=True)
        (work / "relbin" / "agent-report").symlink_to(self.agent_report)
        (work / "relbin" / "herdr-agent").symlink_to(CLI)
        (work / "agent-report").symlink_to(self.agent_report)
        (work / "herdr-agent").symlink_to(CLI)
        commands = ['agent-report note decision "a" --why "b"', "herdr-agent status"]
        old = os.getcwd()
        os.chdir(work)
        self.addCleanup(os.chdir, old)
        for path in ("relbin:/usr/bin:/bin", ":bin", "/usr/bin::/bin", "relbin", ".:/usr/bin", ""):
            with self.subTest(path=path):
                self.env["PATH"] = path
                self.assert_denied(commands)
        self.env["PATH"] = f"relbin:{self.bin}:/usr/bin"
        self.assert_allowed(commands)

    def test_bare_names_with_empty_or_absent_path_denied(self):
        from unittest import mock
        commands = ["herdr-agent status", 'agent-report note decision "a" --why "b"']
        with mock.patch.dict(os.environ, {"PATH": str(self.bin)}):
            self.env["PATH"] = ""
            self.assert_denied(commands)
            del self.env["PATH"]
            self.assert_denied(commands)


class TestRunnersTest(BashGuardBase):
    def test_allowed_runners(self):
        self.assert_allowed([
            "python3 -m unittest", "python3 -m unittest tests.test_x -v", "python -m pytest tests -q",
            "python3.12 -I -B -W ignore -X dev -m pytest tests/test_a.py -k 'not slow' -x",
            "python3 -munittest discover -s tests", "pytest -q tests", "py.test tests", "pytest --co",
            "pytest --cov=src tests", ".venv/bin/python -m pytest tests", "npm test", "npm t", "npm run test:unit",
            "npm test -- --watch=false", "pnpm test", "yarn test --watch=false", "bun test", "npx vitest run",
            "npx jest --runInBand", "npx playwright test", "bunx vitest", "pnpm exec vitest run", "vitest run",
            "jest", "mocha tests", "node --test", "node --test --test-name-pattern=x tests/", "go test ./...",
            "go vet ./...", "cargo test", "make test", "make check", "uv run pytest -q", "uv run python -m unittest",
            "cd /repo && npm test", "timeout 600 python3 -m unittest",
        ])

    def test_denied_runners(self):
        self.assert_denied([
            "python3 script.py", "python3", "python3 -m http.server", "python3 -m pip install x",
            "python3 -m pytest -c x.ini", "python3 -m pytest -vp x", "python3 -m pytest -o addopts=-px",
            "python3 -m pytest --rootdir=/x", "python3 -m pytest --confcutdir=/x", "pytest --junitxml=/repo/a.py",
            "pytest --basetemp=/repo", "pytest -p no:cacheprovider", "npm install", "npm run build",
            "npm test --script-shell=/bin/sh", "npm test -- -u", "npm exec jest", "npx vitest -u",
            "npx vitest --update", "npx jest --updateSnapshot", "npx jest --outputFile=/repo/x",
            "npx playwright test --update-snapshots", "npx eslint --fix .", "npx -y vitest", "yarn add x",
            "pnpm test --config=x", "node a.js", "node --test --require x", "node --test --import=x",
            "go run .", "go test -exec=sh ./...", "go test -toolexec sh ./...", "go test -o /repo/x",
            "go test -c ./...", "go build", "cargo build", "cargo test --config x", "make", "make install",
            "make test CC=sh", "make -f x test", "uv run python script.py", "uv pip install x",
            "/tmp/python3 -m unittest", "PYTEST_ADDOPTS=-px pytest", "GOFLAGS=-toolexec=sh go test",
        ])

    def test_self_authored_code_is_refused(self):
        self.assert_denied([
            'python3 -m unittest discover -s "$HERDR_ARTIFACTS_DIR/prompts"',
            'PYTHONPATH="$HERDR_ARTIFACTS_DIR/prompts" python3 -m unittest',
            'P="$HERDR_ARTIFACTS_DIR"; python3 -m pytest "$P"',
            'export PYTHONPATH="$HERDR_ARTIFACTS_DIR/prompts"; python3 -m unittest',
            "PYTHONPATH=/tmp/evil python3 -m unittest",
            "python3 -m pytest /tmp/test_evil.py",
            "npx vitest run --config=/tmp/x.config.js",
            "cd /tmp && npm test",
            "cd /tmp; cd /repo && python3 -m unittest",
            'cd "$SOMEWHERE_UNKNOWN" && python3 -m unittest',
            'read d; cd "$d" && python3 -m unittest',
            'cd /repo || cd /tmp; make test',
        ])
        self.assert_denied(["python3 -m unittest"], cwd=str(self.art))
        self.assert_denied(["python3 -m unittest"], cwd=None)

    def test_runners_allowed_in_project_under_tmp(self):
        project = str(self.root / "project")
        self.env["CLAUDE_PROJECT_DIR"] = project
        self.assert_allowed(["python3 -m unittest", "python3 -m pytest tests"], cwd=project)
        self.assert_denied([f"echo x > {project}/a.py"], cwd=project)
        self.assert_allowed(["echo x > /tmp/elsewhere.log"], cwd=project)


class WriteTargetsTest(BashGuardBase):
    def test_devices_and_fds(self):
        self.assert_allowed(["ls > /dev/null", "ls 2>/dev/null", "ls >/dev/stderr", "ls &>/dev/null",
                             "ls 2>&1", "ls >&2", "ls 1>&-", "ls > /dev/fd/3", "ls >/dev/tty", "ls >| /dev/null",
                             "cat < /repo/a.py", "cat 0< /repo/a.py", "ls >> /tmp/a.log"])
        self.assert_denied(["ls >&/repo/a.log", "ls &> /repo/a.log", "ls &>> /repo/a.log", "ls 2> /repo/err",
                            "ls >| /repo/a", "cat <> /repo/a.py", "ls 3>/repo/a", "ls >"])

    def test_targets_must_be_absolute_and_literal(self):
        self.env["TMPDIR"] = str(self.root / "tmpdir")
        self.assert_allowed(["ls > /tmp/x.log", "ls > $TMPDIR/x.log", 'ls > "$TMPDIR/a b.log"', "ls > '/tmp/a*b.log'"])
        self.assert_denied(["ls > x.log", "ls > ./x.log", "ls > ~root/x", "ls > /tmp/*.log",
                            "ls > /tmp/a?.log", "ls > /tmp/[ab].log", "ls > /tmp/{x}.log", "ls > /tmp/../repo/a",
                            "ls > $UNKNOWN/x.log", "ls > $TMPDIR:h:h/x"])

    def test_home_inside_temp_is_not_a_bypass(self):
        self.env["HOME"] = "/tmp/home"
        self.assert_allowed(["ls > ~/x.log"])
        self.assert_denied(["HOME=/repo; ls > ~/x.log"])

    def test_artifacts_scope_wins_over_temp_root(self):
        self.env["TMPDIR"] = str(self.root)
        self.assertIsNotNone(self.check(f"ls > {self.art}/plan.md"))
        self.assertIsNone(self.check(f"ls > {self.art}/plan.md", kind="planner"))


class ArithmeticSubscriptTest(BashGuardBase):
    HINT = "use plain integers or delegate the work"

    def test_sc1_scenarios_are_denied(self):
        self.assertEqual(
            self.check("[[ 'a[$(sed -i s/x/y/ src/app.py)]' -eq 0 ]]"),
            PREFIX + "the operand `'a[$(sed -i s/x/y/ src/app.py)]'` of `-eq` must be a plain integer or a variable "
            "holding one: " + bash_guard.ARITH_HINT + ". " + bash_guard.GUIDANCE)
        self.assert_denied(["y='a[$(touch src/x)]'; echo ${x:y}"], contains="`${x:y}` must be plain integers")

    def test_double_bracket_arithmetic_operands(self):
        self.assert_denied([
            "[[ 'a[$(sed -i s/x/y/ src/app.py)]' -eq 0 ]]",
            "[[ $x -gt 'a[1]' ]]",
            "[[ a[0] -ne 1 ]]",
            "x='a[$(touch y)]'; [[ $x -eq 0 ]]",
            "x='a[$(touch y)]'; [[ x -lt 0 ]]",
            "for i in 1 2; do [[ $i -le 1 ]]; done",
            "read n; [[ $n -ge 1 ]]",
            "[[ $1 -eq 0 ]]",
            "[[ 1 -eq 1 && 'a[$(touch y)]' -eq 0 ]]",
            "y=echo; echo='a[$(touch q)]'; [[ 1 -eq 1 || $y -eq 0 ]]",
            "[[ ( 'a[1]' -eq 1 ) ]]",
        ], contains=self.HINT)
        self.assert_allowed([
            "[[ $x -eq 0 ]]",
            "x=3; [[ $x -eq 3 ]]",
            "[[ -n \"$x\" ]]",
            "[[ $x == a* ]]",
            "[[ ${#x} -gt 0 && $# -eq 0 ]]",
            "[[ ( 1 -lt 2 ) ]] && echo ok",
            "if [[ -f a || -d b ]]; then echo y; fi",
            "! [[ -f a ]]",
            "[[ a < b ]] > /tmp/x.log",
        ])

    def test_double_bracket_is_one_command(self):
        self.assert_denied(["[[ -f a", "[[ a ]] b", "[[ a ; rm x ]]", "[[ a | rm x ]]"])
        self.assert_denied(["[[ 1 -eq 1 ]] && rm x"], contains="`rm` is not an allowed command")

    def test_parameter_expansions(self):
        self.assert_denied([
            "y='a[$(touch src/x)]'; echo ${x:y}",
            "echo ${a[$i]}",
            "echo ${a[i]}",
            "echo \"${a[1+1]}\"",
            "echo ${#a[$i]}",
            "echo ${x:$n}",
            "echo ${x:1:n}",
            "echo ${x:1+1}",
            "echo ${a[@]:i}",
            "echo ${x:-${a[$i]}}",
            "z=${a[i]}; echo $z",
            "cat <<EOF > /tmp/x.md\n${a[$i]}\nEOF",
        ], contains=self.HINT)
        self.assert_denied(["echo ${!x}", "cat <<EOF > /tmp/x.md\n${!x}\nEOF"], contains="delegate the work")
        self.assert_denied(["echo ${x@P}"])
        self.assert_allowed([
            "echo ${x:1:2}",
            "echo ${x: -3}",
            "echo ${x:-3}",
            "echo ${a[0]}",
            "echo ${a[-1]}",
            "echo ${a[@]}",
            "echo \"${a[*]}\"",
            "echo ${#x}",
            "echo ${#a[@]}",
            "echo ${@:1:2}",
            "echo ${!a[@]} ${!pre*} $!",
            "echo ${x@Q} ${x,,} ${x#a[bc]} ${x//a/b} ${x:-${y:1}}",
            "echo '${a[$i]}'",
            "cat <<'EOF' > /tmp/x.md\n${a[$i]}\nEOF",
            "cat <<EOF > /tmp/x.md\n${HOME} ${x:-y}\nEOF",
        ])

    def test_arithmetic_commands(self):
        self.assert_denied(["((x=1))", "(( 'a[$(touch y)]' ))", "for ((i=0;i<3;i++)); do ls; done", "let x=1",
                            "let 'a[$(touch y)]'"], contains=self.HINT)
        self.assert_denied(["echo $((1))", "echo $[1]"])
        self.assert_allowed(["( (ls) )"])

    def test_variable_name_operands(self):
        self.assert_denied([
            "[[ -v 'a[$(touch y)]' ]]",
            "test -v 'a[$(touch y)]'",
            "[ -v 'a[$(touch y)]' ]",
            "[ -R 'a[i]' ]",
            "x='a[$(touch y)]'; [[ -v $x ]]",
            "read 'a[$(touch y)]' <<< v",
            "read -r 'a[0]'",
            "read -a 'a[1]'",
            "read *",
        ], contains="delegate the work")
        self.assert_denied([
            "x='-v a[$(touch y)]'; test $x",
            "for f in a; do [ -f $f ]; done",
            "for f in a; do [ \"$f\" 'a[1]' ]; done",
            "test -f *",
        ])
        self.assert_allowed([
            "[[ -v x ]]",
            "[[ -v a[0] ]]",
            "[ -v x ]",
            "[ -n \"$x\" ]",
            "for f in a; do [ -f \"$f\" ]; done",
            "[ \"$a\" = \"$b\" ]",
            "test -f a",
            "read -r line",
            "read -rp 'p> ' -a arr x",
            "read -d '' -r x",
        ])


if __name__ == "__main__":
    unittest.main()
