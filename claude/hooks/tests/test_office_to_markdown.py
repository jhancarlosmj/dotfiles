"""Tests for office_to_markdown.py, the PostToolBatch hook that converts Office files.

A stand-in markitdown keeps these fast and independent of the installed tool.

Run: python3 -I -m unittest discover -s claude/hooks/tests
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "office_to_markdown.py"
REJECTED = "<tool_use_error>This tool cannot read binary files. The file appears to be a binary .docx file.</tool_use_error>"
# Called as: markitdown SOURCE -o TARGET. Copies the text, logs the call.
FAKE = """#!/bin/sh
echo "$1" >> "$CALLS"
if grep -q BROKEN "$1"; then echo "Traceback" >&2; echo "bad file" >&2; exit 1; fi
cat "$1" > "$3"
"""


class OfficeToMarkdownTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name).resolve()
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        self.calls = self.dir / "calls"
        fake = self.bin / "markitdown"
        fake.write_text(FAKE)
        fake.chmod(0o755)
        (self.dir / "tmp").mkdir()

    def run_script(self, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.dir),
            "TMPDIR": str(self.dir / "tmp"),
            "CALLS": str(self.calls),
        }
        return subprocess.run(
            [sys.executable, "-I", str(HOOK), *args],
            input=stdin, capture_output=True, text=True, timeout=20, env=env,
        )

    def file(self, name: str, text: str) -> Path:
        path = self.dir / name
        path.write_text(text)
        return path

    def hook(self, *paths, response: str = REJECTED, tool: str = "Read") -> str:
        calls = [
            {"tool_name": tool, "tool_input": {"file_path": str(p)}, "tool_response": response}
            for p in paths
        ]
        event = {"hook_event_name": "PostToolBatch", "cwd": str(self.dir), "tool_calls": calls}
        proc = self.run_script(stdin=json.dumps(event))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        if not proc.stdout:
            return ""
        output = json.loads(proc.stdout)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolBatch")
        return output["additionalContext"]

    def copies(self) -> list[Path]:
        return sorted((self.dir / "tmp").rglob("*.md"))

    def test_gives_the_path_of_a_copy_and_leaves_the_original_alone(self) -> None:
        source = self.file("my report.docx", "# Title")
        context = self.hook(source)
        [copy] = self.copies()
        self.assertIn(f"read the Markdown copy at {copy}", context)
        self.assertEqual(copy.read_text(), "# Title")
        self.assertEqual(source.read_text(), "# Title")
        self.assertEqual(copy.parent.parent.stat().st_mode & 0o077, 0)

    def test_converts_every_office_file_of_a_batch(self) -> None:
        paths = [self.file(n, n) for n in ("a.docx", "b.PPTX", "c.xlsx")]
        self.hook(*paths)
        self.assertEqual({c.read_text() for c in self.copies()}, {"a.docx", "b.PPTX", "c.xlsx"})

    def test_resolves_a_relative_path_against_the_session_folder(self) -> None:
        self.file("a.docx", "text")
        self.assertIn("read the Markdown copy", self.hook("a.docx"))

    def test_stays_silent_when_there_is_nothing_to_convert(self) -> None:
        office = self.file("a.docx", "text")
        self.assertEqual(self.hook(self.file("a.pdf", "text")), "")
        self.assertEqual(self.hook(self.file("a.png", "text")), "")
        self.assertEqual(self.hook(self.dir / "missing.docx"), "")
        self.assertEqual(self.hook(office, tool="Edit"), "")
        self.assertEqual(self.hook(office, response="1\ttext"), "")
        self.assertFalse(self.calls.exists())

    def test_ignores_malformed_input(self) -> None:
        for stdin in ("", "not json", "[]", '{"tool_calls": [1]}'):
            proc = self.run_script(stdin=stdin)
            self.assertEqual((proc.returncode, proc.stdout), (0, ""), stdin)

    def test_reuses_the_copy_until_the_file_changes(self) -> None:
        source = self.file("a.docx", "one")
        self.hook(source)
        self.hook(source)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        source.write_text("two, longer")
        self.hook(source)
        self.assertEqual(len(self.calls.read_text().splitlines()), 2)

    def test_says_so_when_the_conversion_fails(self) -> None:
        context = self.hook(self.file("a.docx", "BROKEN"))
        self.assertIn("NOT converted", context)
        self.assertIn("bad file", context)
        self.assertNotIn("read the Markdown copy", context)
        self.assertEqual(self.copies(), [])

    def test_says_so_when_there_is_no_text(self) -> None:
        for text in ("", " \n", "<!-- Slide number: 1 -->\n![](Picture1.jpg)\n"):
            context = self.hook(self.file("a.pptx", text))
            self.assertIn("NO TEXT", context, repr(text))
            self.assertNotIn("read the Markdown copy", context)

    def test_says_how_to_install_a_missing_markitdown(self) -> None:
        (self.bin / "markitdown").unlink()
        self.assertIn("uv tool install", self.hook(self.file("a.docx", "text")))

    def test_command_line_reports_each_file_and_its_exit_status(self) -> None:
        good, bad = self.file("a.docx", "text"), self.file("b.docx", "BROKEN")
        self.assertEqual(self.run_script(str(good)).returncode, 0)
        both = self.run_script(str(good), str(bad))
        self.assertEqual(both.returncode, 1)
        self.assertEqual(len(both.stdout.splitlines()), 2)
        self.assertEqual(self.run_script(str(self.file("a.pdf", "x"))).returncode, 2)
        self.assertEqual(self.run_script(str(self.dir / "missing.docx")).returncode, 1)


if __name__ == "__main__":
    unittest.main()
