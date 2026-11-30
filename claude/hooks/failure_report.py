"""Count what goes wrong across every Claude Code session, to choose what to fix first.

A retro reads one session. This reads all of them under ~/.claude/projects and
counts the failures that repeat, ranked by how many sessions each one reached:

- a hook that blocked a turn or a tool call (Stop, PreToolUse and the rest),
  keyed by the hook's script, or by the opening of its message when the record
  does not name the script;
- a tool call that failed for any other reason, keyed by tool and the opening
  of the error;
- a loop: the same tool called with the same input three times or more in one
  session;
- an interruption by Jhan Carlos, and a tool call he refused.

The report quotes the opening of each message, so it may hold paths and text
from private sessions: it goes to stdout or to the file --out names, never to
a repository.

Run: python3 -I claude/hooks/failure_report.py [--since YYYY-MM-DD] [--project TEXT] [--out FILE]
"""

import argparse
import collections
import json
import re
import sys
from pathlib import Path

ROOT = Path.home() / ".claude" / "projects"
LOOP_MIN = 3
SAMPLES = 3
# Only these lines can hold a failure or a tool call; the rest is skipped unparsed,
# since the projects folder runs to gigabytes.
MARKERS = ('"tool_use"', '"is_error"', "hook_blocking_error", "Request interrupted")
HOOK_ERROR_RE = re.compile(r"^(\w+)(?::(\S+))? hook error: (?:\[([^\]]*)\]: )?(.*)", re.S)
SCRIPT_RE = re.compile(r"([\w.-]+\.(?:sh|py|js|ts))")
REFUSED = ("The user doesn't want to proceed", "user rejected", "was rejected by the user")


def _norm(text, size=80):
    """The first line of a message, with numbers folded, so repeats share a key."""
    line = next((l.strip() for l in (text or "").splitlines() if l.strip()), "")
    return re.sub(r"\d+", "N", line)[:size]


def _result_text(block):
    c = block.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(b.get("text", "") for b in c if isinstance(b, dict))
    return ""


def _script(command):
    m = SCRIPT_RE.search(command or "")
    return m.group(1) if m else None


class Tally:
    """One failure kind: sessions reached, total count and a few samples."""

    def __init__(self):
        self.count = collections.Counter()
        self.sessions = collections.defaultdict(set)
        self.samples = collections.defaultdict(list)

    def add(self, key, session, where, excerpt):
        self.count[key] += 1
        self.sessions[key].add(session)
        if len(self.samples[key]) < SAMPLES and where not in [s[0] for s in self.samples[key]]:
            self.samples[key].append((where, excerpt))

    def ranked(self):
        return sorted(self.count, key=lambda k: (-len(self.sessions[k]), -self.count[k], k))


def scan_file(path, tallies, since=None):
    """Add one transcript's failures to the tallies. Returns True when it was read."""
    session = path.stem
    project = path.parent.name if path.parent.name != "subagents" else path.parent.parent.parent.name
    calls = {}
    repeats = collections.Counter()
    seen_any = False
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return False
    with fh:
        for line in fh:
            if not any(m in line for m in MARKERS):
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            stamp = rec.get("timestamp") or ""
            if since and stamp and stamp[:10] < since:
                continue
            seen_any = True
            where = f"{project} {session[:8]} {stamp[:16]}"
            att = rec.get("attachment") or {}
            if att.get("type") == "hook_blocking_error":
                err = att.get("blockingError") or {}
                msg = err.get("blockingError", "") if isinstance(err, dict) else str(err)
                cmd = err.get("command", "") if isinstance(err, dict) else ""
                key = f"{att.get('hookEvent') or att.get('hookName')}: {_script(cmd) or _norm(msg, 50)}"
                tallies["hook"].add(key, session, where, _norm(msg, 160))
                continue
            content = (rec.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict):
                    continue
                kind = b.get("type")
                if kind == "tool_use":
                    calls[b.get("id")] = b.get("name", "?")
                    sig = (b.get("name"), json.dumps(b.get("input"), sort_keys=True))
                    repeats[sig] += 1
                    if repeats[sig] == LOOP_MIN:
                        tallies["loop"].add(b.get("name", "?"), session, where, _norm(sig[1], 160))
                elif kind == "text" and "[Request interrupted by user" in (b.get("text") or ""):
                    tallies["human"].add("interrupted", session, where, "")
                elif kind == "tool_result" and b.get("is_error"):
                    text = _result_text(b)
                    tool = calls.get(b.get("tool_use_id"), "?")
                    hook = HOOK_ERROR_RE.match(text.strip())
                    if any(r in text for r in REFUSED):
                        tallies["human"].add(f"refused {tool}", session, where, _norm(text, 160))
                    elif hook:
                        event, _, cmd, msg = hook.groups()
                        key = f"{event}: {_script(cmd) or _norm(msg, 50)}"
                        tallies["hook"].add(key, session, where, _norm(msg, 160))
                    else:
                        # A failed command opens with its exit status, which says
                        # nothing on its own; the line after it is the error.
                        body = re.sub(r"^\s*Exit code \d+\s*\n", "", text)
                        tallies["tool"].add(f"{tool}: {_norm(body, 60)}", session, where, "")
    return seen_any


SECTIONS = (
    ("hook", "Hooks that blocked"),
    ("tool", "Tool calls that failed"),
    ("loop", f"Loops (same call {LOOP_MIN}+ times in a session)"),
    ("human", "Interruptions and refusals"),
)


def report(tallies, read, top):
    out = [f"# Failures across {read} sessions", ""]
    for name, title in SECTIONS:
        t = tallies[name]
        out += [f"## {title}", ""]
        keys = t.ranked()[:top]
        if not keys:
            out += ["None.", ""]
            continue
        out += ["| Sessions | Times | Failure |", "|---:|---:|---|"]
        out += [f"| {len(t.sessions[k])} | {t.count[k]} | `{k.replace('|', '/')}` |" for k in keys]
        out.append("")
        for k in keys[:5]:
            out.append(f"- `{k.replace('|', '/')}`")
            out += [f"  - {w}{': ' + e if e else ''}" for w, e in t.samples[k]]
        out.append("")
    return "\n".join(out)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--since", help="only records on or after this date, YYYY-MM-DD")
    p.add_argument("--project", help="only project folders whose name holds this text")
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--out", type=Path)
    a = p.parse_args(argv)
    if a.since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.since):
        p.error("--since takes YYYY-MM-DD")
    tallies = collections.defaultdict(Tally)
    read = 0
    for path in sorted(a.root.rglob("*.jsonl")):
        if a.project and a.project not in str(path.relative_to(a.root)).split("/")[0]:
            continue
        read += scan_file(path, tallies, a.since)
    text = report(tallies, read, a.top)
    if a.out:
        a.out.write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
