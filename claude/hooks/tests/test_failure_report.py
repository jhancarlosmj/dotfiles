"""Tests for failure_report.py: failures counted across sessions, ranked by reach.

Run: python3 -I -m unittest discover -s claude/hooks/tests
"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import failure_report  # noqa: E402

STAMP = "2026-11-20T10:00:00.000Z"


def call(uid, name, inp, stamp=STAMP):
    return {"type": "assistant", "timestamp": stamp, "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": uid, "name": name, "input": inp}]}}


def failed(uid, text, stamp=STAMP):
    return {"type": "user", "timestamp": stamp, "toolUseResult": text, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": uid, "is_error": True, "content": text}]}}


def stop_block(command, message, stamp=STAMP):
    return {"type": "attachment", "timestamp": stamp, "attachment": {
        "type": "hook_blocking_error", "hookName": "Stop", "hookEvent": "Stop",
        "blockingError": {"blockingError": message, "command": command}}}


def interrupted(stamp=STAMP):
    return {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": [
        {"type": "text", "text": "[Request interrupted by user]"}]}}


class FailureReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def session(self, project, name, records):
        folder = self.root / project
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.jsonl").write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")

    def run_report(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            failure_report.main(["--root", str(self.root), *args])
        return out.getvalue()

    def test_a_stop_hook_is_keyed_by_its_script(self):
        self.session("p", "s1", [stop_block('"$HOME/x/reply-length-gate.sh"', "Reply is 190 words")])
        self.assertIn("| 1 | 1 | `Stop: reply-length-gate.sh` |", self.run_report())

    def test_a_pretooluse_refusal_names_the_script_in_brackets(self):
        text = 'PreToolUse:Bash hook error: ["$CLAUDE_PROJECT_DIR/.claude/hooks/commit-gate.sh"]: commit-gate: no commits on develop.'
        self.session("p", "s1", [call("a", "Bash", {"command": "git commit"}), failed("a", text)])
        self.assertIn("`PreToolUse: commit-gate.sh`", self.run_report())

    def test_a_refusal_without_a_script_is_keyed_by_its_message(self):
        text = "PreToolUse:Bash hook error: Blocked: this is a delete outside session scratch (rm x)"
        self.session("p", "s1", [call("a", "Bash", {"command": "rm x"}), failed("a", text)])
        self.assertIn("`PreToolUse: Blocked: this is a delete outside session scratch ", self.run_report())

    def test_ranking_follows_sessions_reached_not_times(self):
        # One session blocked five times ranks below a hook that reached two sessions once each.
        self.session("p", "s1", [stop_block("loud-gate.sh", "x")] * 5)
        self.session("p", "s2", [stop_block("wide-gate.sh", "x")])
        self.session("p", "s3", [stop_block("wide-gate.sh", "x")])
        text = self.run_report()
        self.assertLess(text.index("wide-gate.sh"), text.index("loud-gate.sh"))
        self.assertIn("| 2 | 2 | `Stop: wide-gate.sh` |", text)
        self.assertIn("| 1 | 5 | `Stop: loud-gate.sh` |", text)

    def test_a_failed_command_is_keyed_by_its_error_not_its_exit_status(self):
        self.session("p", "s1", [call("a", "Bash", {"command": "ls nope"}),
                                 failed("a", "Exit code 1\nls: nope: No such file or directory")])
        self.assertIn("`Bash: ls: nope: No such file or directory`", self.run_report())

    def test_numbers_are_folded_so_repeats_share_a_key(self):
        self.session("p", "s1", [call("a", "Read", {"file_path": "/x"}), failed("a", "File has 1200 lines")])
        self.session("p", "s2", [call("b", "Read", {"file_path": "/y"}), failed("b", "File has 87 lines")])
        self.assertIn("| 2 | 2 | `Read: File has N lines` |", self.run_report())

    def test_a_loop_is_the_same_call_three_times(self):
        same = {"command": "gh pr view 1"}
        self.session("p", "twice", [call("a", "Bash", same), call("b", "Bash", same)])
        self.assertIn("## Loops (same call 3+ times in a session)\n\nNone.", self.run_report())
        self.session("p", "thrice", [call(u, "Bash", same) for u in "abcd"])
        self.assertIn("| 1 | 1 | `Bash` |", self.run_report())

    def test_interruptions_and_refusals_are_counted(self):
        self.session("p", "s1", [interrupted(), call("a", "Edit", {}),
                                 failed("a", "The user doesn't want to proceed with this tool use.")])
        text = self.run_report()
        self.assertIn("`interrupted`", text)
        self.assertIn("`refused Edit`", text)

    def test_since_drops_older_records(self):
        self.session("p", "old", [stop_block("old-gate.sh", "x", stamp="2026-10-01T00:00:00Z")])
        self.session("p", "new", [stop_block("new-gate.sh", "x")])
        text = self.run_report("--since", "2026-11-01")
        self.assertNotIn("old-gate.sh", text)
        self.assertIn("new-gate.sh", text)

    def test_project_keeps_only_matching_folders(self):
        self.session("-Users-a-edtech", "s1", [stop_block("edtech-gate.sh", "x")])
        self.session("-Users-a-other", "s2", [stop_block("other-gate.sh", "x")])
        text = self.run_report("--project", "edtech")
        self.assertIn("edtech-gate.sh", text)
        self.assertNotIn("other-gate.sh", text)

    def test_a_subagent_transcript_counts_under_its_project(self):
        folder = self.root / "-Users-a-edtech" / "parent" / "subagents"
        folder.mkdir(parents=True)
        (folder / "agent-1.jsonl").write_text(json.dumps(stop_block("sub-gate.sh", "x")), encoding="utf-8")
        text = self.run_report("--project", "edtech")
        self.assertIn("`Stop: sub-gate.sh`", text)
        self.assertIn("- -Users-a-edtech agent-1", text)

    def test_broken_lines_are_skipped(self):
        folder = self.root / "p"
        folder.mkdir()
        (folder / "s.jsonl").write_text('{"is_error": broken\n' + json.dumps(stop_block("ok-gate.sh", "x")),
                                        encoding="utf-8")
        self.assertIn("`Stop: ok-gate.sh`", self.run_report())

    def test_a_pipe_in_a_key_does_not_break_the_table(self):
        self.session("p", "s1", [call("a", "Bash", {}), failed("a", "Exit code 2\nbad | worse")])
        self.assertIn("`Bash: bad / worse`", self.run_report())

    def test_since_must_be_a_date(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_report("--since", "yesterday")


if __name__ == "__main__":
    unittest.main()
