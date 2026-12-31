#!/usr/bin/env python3
"""Convert Word, PowerPoint and Excel files to Markdown so the agent can read them.

Two ways in, one conversion:

- PostToolBatch hook (no arguments, JSON on stdin). Read rejects these files as
  binary before PreToolUse runs, so a PreToolUse hook never sees them. The batch
  event does: it carries the rejected call, and this hook answers with the path
  of a Markdown copy.
- Command line: python3 -I office_to_markdown.py FILE...
  Prints one line per file and exits 1 if any file gave no usable text.

The copy goes to a private folder under $TMPDIR, keyed by path, size and
modification time, so an edited file is converted again. The original is only
ever read. Conversion is local: only markitdown's offline Office converters run.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

EXTENSIONS = {".docx", ".pptx", ".xlsx"}
INSTALL = "uv tool install --python 3.12 'markitdown[docx,pptx,xlsx]==0.1.10'"
TIMEOUT_SECONDS = 60
# What markitdown writes for a slide or picture that holds no text of its own.
NOT_TEXT = re.compile(r"<!--.*?-->|!\[[^\]]*\]\([^)]*\)", re.DOTALL)


def find_markitdown() -> str | None:
    fallback = Path.home() / ".local" / "bin" / "markitdown"
    return shutil.which("markitdown") or (str(fallback) if fallback.is_file() else None)


def output_path(source: Path) -> Path:
    stat = source.stat()
    key = f"{source}\0{stat.st_size}\0{stat.st_mtime_ns}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:16]
    root = Path(tempfile.gettempdir()) / f"office-to-markdown-{os.getuid()}"
    return root / digest / f"{source.name}.md"


def convert(source: Path) -> tuple[bool, str]:
    """Return (usable, message for the agent)."""
    failed = f"{source}: NOT converted, so its content is still unread. "
    try:
        source = source.resolve(strict=True)
        target = output_path(source)
        if not target.is_file():
            tool = find_markitdown()
            if tool is None:
                return False, f"{failed}markitdown is not installed. Install: {INSTALL}"
            # One by one: mkdir(parents=True) ignores the mode for the parents.
            for folder in (target.parent.parent, target.parent):
                folder.mkdir(mode=0o700, exist_ok=True)
            # Write aside, then rename: a killed run never leaves a partial copy.
            partial = target.with_name(f".{os.getpid()}.partial")
            try:
                run = subprocess.run(
                    [tool, str(source), "-o", str(partial)],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=TIMEOUT_SECONDS,
                )
                if run.returncode != 0 or not partial.is_file():
                    lines = run.stderr.strip().splitlines() or ["no error message"]
                    return False, f"{failed}markitdown failed: {lines[-1][:300]}"
                partial.replace(target)
            finally:
                partial.unlink(missing_ok=True)
        text = target.read_text(encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return False, f"{failed}markitdown took over {TIMEOUT_SECONDS} s."
    except OSError as error:
        return False, f"{failed}{error}"
    if not NOT_TEXT.sub("", text).strip():
        return False, (
            f"{source}: converted, but it holds NO TEXT. The content is probably "
            "in images: do not report the file as empty; look at the original."
        )
    return True, f"{source}: read the Markdown copy at {target}"


def rejected_office_reads(event: dict) -> list[Path]:
    paths: dict[Path, None] = {}
    for call in event.get("tool_calls") or []:
        if call.get("tool_name") != "Read":
            continue
        # Only a rejected Read: if Read ever learns these formats, stay out of it.
        if "cannot read binary files" not in str(call.get("tool_response")):
            continue
        name = (call.get("tool_input") or {}).get("file_path") or ""
        path = Path(event.get("cwd") or ".") / Path(name).expanduser()
        if path.suffix.lower() in EXTENSIONS and path.is_file():
            paths[path] = None
    return list(paths)


def convert_all(paths: list[Path]) -> list[tuple[bool, str]]:
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(convert, paths))


def run_hook() -> int:
    try:
        event = json.load(sys.stdin)
        paths = rejected_office_reads(event)
    except (ValueError, AttributeError, TypeError):
        return 0
    if not paths:
        return 0
    lines = [message for _, message in convert_all(paths)]
    context = (
        "Read cannot open Office files, so the office-to-markdown hook handled them:\n- "
        + "\n- ".join(lines)
        + "\nThe copies are for reading only. Make any edit on the original. Images, "
        "layout and Excel formulas are not in the copy."
    )
    output = {"hookEventName": "PostToolBatch", "additionalContext": context}
    print(json.dumps({"hookSpecificOutput": output}))
    return 0


def run_cli(names: list[str]) -> int:
    paths = [Path(name).expanduser() for name in names]
    wrong = [str(p) for p in paths if p.suffix.lower() not in EXTENSIONS]
    if wrong:
        print(f"Only .docx, .pptx and .xlsx: {', '.join(wrong)}", file=sys.stderr)
        return 2
    results = convert_all(paths)
    for _, message in results:
        print(message)
    return 0 if all(usable for usable, _ in results) else 1


if __name__ == "__main__":
    sys.exit(run_cli(sys.argv[1:]) if len(sys.argv) > 1 else run_hook())
