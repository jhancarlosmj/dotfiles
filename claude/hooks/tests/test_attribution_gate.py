"""Tests for attribution-gate.sh: commits and pull requests carry no session attribution.

Run: python3 -I -m unittest discover -s claude/hooks/tests
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parent.parent / "attribution-gate.sh"
REPO = Path(__file__).resolve().parents[3]
SESSION = "https://claude.ai/code/session_0123456789abcdefABCDEF"

# The shape of 5faa433, with a made-up session id.
LEAKED = f"""docs(claude): ask for clarifications in Castilian

- Every skill asks in Castilian Spanish.

Claude-Session: {SESSION}"""

# 495bfa9: a correct message that still names the project's own scope.
CLEAN = """docs(claude): name Jhan Carlos as the owner in place of Warren

- The global instructions, the gates' messages and their comments
  named the person the repo was cloned from
- Warren's own infrastructure in setup.sh and rag/ is left as it is"""


def run_gate(command, cwd="/Users/me/project", tool="Bash"):
    """Return the deny reason, or None when the command is allowed."""
    payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": cwd}
    proc = subprocess.run(
        ["bash", str(GATE)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=15, check=True,
    )
    if not proc.stdout.strip():
        return None
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    return out["permissionDecisionReason"]


def commit_stdin(message):
    return f"git commit -F - <<'EOF'\n{message}\nEOF"


def git_message(sha):
    proc = subprocess.run(["git", "-C", str(REPO), "log", "-1", "--format=%B", sha],
                          capture_output=True, text=True)
    return proc.stdout if proc.returncode == 0 else None


class RealCaseTest(unittest.TestCase):
    def test_refuses_the_leaked_commit_message(self):
        reason = run_gate(commit_stdin(LEAKED))
        self.assertIn("`Claude-Session:`", reason)
        self.assertIn("CLAUDE.md § 5", reason)

    def test_refuses_5faa433_as_written(self):
        message = git_message("5faa433")
        if message is None:
            self.skipTest("5faa433 is not in this clone")
        self.assertIn("`Claude-Session:`", run_gate(commit_stdin(message)))

    def test_refuses_a_pr_body_file_ending_in_a_session_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "body.md").write_text(f"## Summary\n\n- Fix the gate\n\n{SESSION}\n", encoding="utf-8")
            reason = run_gate('gh pr create --title "fix: gate" --body-file body.md', cwd=tmp)
        self.assertIn("`claude.ai/code/session`", reason)
        self.assertIn("body.md", reason)

    def test_allows_the_clean_commit_message(self):
        self.assertIsNone(run_gate(commit_stdin(CLEAN)))

    def test_allows_495bfa9_as_written(self):
        message = git_message("495bfa9")
        if message is None:
            self.skipTest("495bfa9 is not in this clone")
        self.assertIsNone(run_gate(commit_stdin(message)))


class MarkerTest(unittest.TestCase):
    def test_refuses_each_marker(self):
        for line, name in [
            (SESSION, "claude.ai/code/session"),
            ("Claude-Session: abc", "Claude-Session:"),
            ("Co-Authored-By: Claude Opus 4.6 <x@example.com>", "Co-Authored-By: Claude"),
            ("Co-authored-by: claude", "Co-Authored-By: Claude"),
            ("Co-Authored-By: Bot <noreply@anthropic.com>", "noreply@anthropic.com"),
            ("Generated with Claude Code", "Generated with Claude"),
            ("Generated with [Claude Code](https://example.com)", "Generated with Claude"),
        ]:
            reason = run_gate(commit_stdin(f"fix(x): y\n\n{line}"))
            self.assertIsNotNone(reason, line)
            self.assertIn(f"`{name}`", reason, line)
            self.assertIn(line, reason)

    def test_one_line_with_two_markers_is_named_once(self):
        reason = run_gate(commit_stdin("fix(x): y\n\nCo-Authored-By: Claude <noreply@anthropic.com>"))
        self.assertIn("`Co-Authored-By: Claude` and `noreply@anthropic.com`", reason)
        self.assertEqual(reason.count("on the line"), 1)

    def test_allows_prose_that_only_names_the_rule(self):
        for message in [
            "docs(claude): drop Co-authored-by trailers from the commit rule",
            "docs(claude): name the session note pages",
            "feat(claude): add the anthropic SDK guide",
        ]:
            self.assertIsNone(run_gate(commit_stdin(message)), message)


class CommandShapeTest(unittest.TestCase):
    def assertBlocked(self, command, **kw):
        self.assertIsNotNone(run_gate(command, **kw), command)

    def assertAllowed(self, command, **kw):
        self.assertIsNone(run_gate(command, **kw), command)

    def test_refuses_every_way_of_passing_the_message(self):
        trailer = "Claude-Session: abc"
        for cmd in [
            f'git commit -m "fix: x" -m "{trailer}"',
            f"git commit -m \"$(cat <<'EOF'\nfix: x\n\n{trailer}\nEOF\n)\"",
            f"git add -A && git commit -F - <<'EOF'\nfix: x\n\n{trailer}\nEOF",
            f'cd /tmp && GIT_EDITOR=true git -C repo commit --amend -m "{trailer}"',
            f"bash -c 'git commit -m \"{trailer}\"'",
            f"ssh host 'cd repo && git commit -m \"{trailer}\"'",
            f'gh pr create --title t --body "x\n\n{SESSION}"',
            f'gh pr edit 12 --body "{SESSION}"',
        ]:
            self.assertBlocked(cmd)

    def test_reads_the_message_file_in_every_spelling(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "repo").mkdir()
            Path(tmp, "repo", "msg.txt").write_text(f"fix: x\n\n{SESSION}\n", encoding="utf-8")
            Path(tmp, "ok.txt").write_text("fix: x\n", encoding="utf-8")
            for cmd in [
                "git commit -F repo/msg.txt",
                "git commit --file repo/msg.txt",
                "git commit --file=repo/msg.txt",
                "git commit -Frepo/msg.txt",
                "git commit -aF repo/msg.txt",
                "cd repo && git commit -F msg.txt",
                "git -C repo commit -F msg.txt",
                "gh pr create -t t -F repo/msg.txt",
                "gh pr edit --body-file=repo/msg.txt",
            ]:
                self.assertBlocked(cmd, cwd=tmp)
            self.assertAllowed("git commit -F ok.txt", cwd=tmp)
            self.assertAllowed("git commit -F missing.txt", cwd=tmp)

    def test_allows_commands_that_write_no_commit_or_pr(self):
        for cmd in [
            'grep -rn "Claude-Session:" .',
            "git log --grep 'noreply@anthropic.com'",
            f'echo "{SESSION}"',
            'gh pr view 12 --json body',
            f'gh issue create --body "{SESSION}"',
        ]:
            self.assertAllowed(cmd)

    def test_ignores_other_tools(self):
        self.assertAllowed(commit_stdin(LEAKED), tool="Read")


class HistoryTest(unittest.TestCase):
    """Run over every commit message here, the gate flags only 5faa433 and d210f7c."""

    def test_flags_only_the_two_attributed_commits(self):
        proc = subprocess.run(["git", "-C", str(REPO), "log", "--format=%H%x00%B%x01"],
                              capture_output=True, text=True)
        if proc.returncode != 0 or git_message("5faa433") is None or git_message("d210f7c") is None:
            self.skipTest("the repository history is not available")
        flagged = set()
        for entry in proc.stdout.split("\x01"):
            sha, _, message = entry.strip("\n").partition("\x00")
            if sha and run_gate(f"git commit -F - <<'MSG_END'\n{message}\nMSG_END"):
                flagged.add(sha[:7])
        self.assertEqual(flagged, {"5faa433", "d210f7c"})


if __name__ == "__main__":
    unittest.main()
