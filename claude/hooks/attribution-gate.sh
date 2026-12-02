#!/bin/bash
# PreToolUse gate: a commit or pull request carries no session attribution.
#
# Refuses `git commit` and `gh pr create|edit` when the command, or the file
# named by -F, --file or --body-file, holds a claude.ai/code/session link, a
# Claude-Session: line, a Co-Authored-By: Claude trailer, noreply@anthropic.com
# or "Generated with Claude". CLAUDE.md § 5 already forbids all of them, but the
# harness asks for them in every session and agents kept following the reminder
# over the rule: one commit here and four pull requests elsewhere shipped them.
#
# The whole command is searched, heredoc bodies included, so `-F - <<'EOF'`
# and `-m "$(cat <<'EOF' ...)"` are covered. A message file is read where the
# command runs, after any `cd` or `git -C`. bash -c and ssh payloads are read
# the same way; a remote file cannot be read, so only its command is searched.
set -uo pipefail
input=$(cat)
INPUT="$input" python3 - <<'PY'
import json, os, re, shlex, sys

try:
    call = json.loads(os.environ["INPUT"])
except Exception:
    sys.exit(0)
if call.get("tool_name") != "Bash":
    sys.exit(0)
command = (call.get("tool_input") or {}).get("command", "") or ""
cwd = call.get("cwd") or os.getcwd()

MARKERS = [
    ("claude.ai/code/session", re.compile(r"claude\.ai/code/session", re.I)),
    ("Claude-Session:", re.compile(r"\bClaude-Session:", re.I)),
    ("Co-Authored-By: Claude", re.compile(r"\bCo-Authored-By:\s*Claude\b", re.I)),
    ("noreply@anthropic.com", re.compile(r"\bnoreply@anthropic\.com\b", re.I)),
    # The harness writes it as a Markdown link: "Generated with [Claude Code](...)".
    ("Generated with Claude", re.compile(r"\bGenerated with \[?Claude\b", re.I)),
]
WRAPPERS = {"sudo", "command", "exec", "nohup", "time", "nice", "env"}
SEPARATORS = {";", "&&", "||", "|", "&", "\n"}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?^\s*\2\s*$", re.S | re.M)
GIT_FILE = re.compile(r"^-[a-zA-Z]*F$")


def tokens(text):
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|")
    lexer.whitespace_split = True
    lexer.commenters = "#"
    try:
        return list(lexer)
    except ValueError:
        # Unbalanced quotes: fall back to a plain split so detection still runs.
        return text.split()


def segments(text):
    # A heredoc body is the message itself, not commands.
    text = HEREDOC.sub(" ", text)
    seg = []
    for tok in tokens(text.replace("\n", " ; ")):
        if tok in SEPARATORS or set(tok) <= set(";&|"):
            if seg:
                yield seg
            seg = []
        else:
            seg.append(tok)
    if seg:
        yield seg


def strip_prefix(seg):
    seg = list(seg)
    while seg and (seg[0] in WRAPPERS or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", seg[0])):
        seg.pop(0)
        if seg and seg[0].startswith("-") and seg[0] != "--":
            seg.pop(0)  # a wrapper's own flag, e.g. sudo -n
    return seg


def resolve(path, here):
    if not path or path == "-" or "$" in path or "`" in path or here.startswith("~"):
        return None
    if path.startswith("~"):
        path = os.path.expanduser(path)
        if path.startswith("~"):
            return None
    return os.path.normpath(path if path.startswith("/") else os.path.join(here, path))


def file_args(args, long_flags, git_style):
    """Values of -F and the given long flags, in every spelling git and gh accept."""
    out = []
    for i, a in enumerate(args):
        nxt = args[i + 1] if i + 1 < len(args) else ""
        if a in long_flags or a == "-F" or (git_style and GIT_FILE.match(a)):
            out.append(nxt)
        elif any(a.startswith(f + "=") for f in long_flags):
            out.append(a.split("=", 1)[1])
        elif a.startswith("-F") and len(a) > 2:
            out.append(a[2:].lstrip("="))
    return out


def targets(text, here, remote=False):
    """Yield (label, message files) for each commit or PR write in the command."""
    for seg in segments(text):
        seg = strip_prefix(seg)
        if not seg:
            continue
        if seg[0] == "cd":
            dest = seg[1] if len(seg) > 1 else "~"
            here = "~unknown" if ("$" in dest or dest.startswith("~")) else os.path.normpath(os.path.join(here, dest))
            continue
        prog, args = os.path.basename(seg[0]), seg[1:]
        if prog == "ssh":
            i = 0
            while i < len(args) and args[i].startswith("-"):
                i += 2 if re.fullmatch(r"-[bcDEeFIiJLlmOopQRSWw]", args[i]) else 1
            payload = " ".join(args[i + 1:])
            if payload:
                yield from targets(payload, "~remote", remote=True)
        elif prog in ("bash", "sh", "zsh") and "-c" in args:
            idx = args.index("-c")
            if idx + 1 < len(args):
                yield from targets(args[idx + 1], here, remote)
        elif prog == "git":
            # Skip global options such as -C dir to reach the subcommand.
            i, repo = 0, here
            while i < len(args) and args[i].startswith("-"):
                if args[i] == "-C" and i + 1 < len(args):
                    repo = resolve(args[i + 1], here) or "~unknown"
                i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree") else 1
            if i < len(args) and args[i] == "commit":
                files = file_args(args[i + 1:], ("--file",), git_style=True)
                yield "commit message", [] if remote else [resolve(f, repo) for f in files]
        elif prog == "gh" and len(args) >= 2 and args[0] == "pr" and args[1] in ("create", "edit"):
            files = file_args(args[2:], ("--body-file",), git_style=False)
            yield "pull request body", [] if remote else [resolve(f, here) for f in files]


def found(text):
    """(marker, the line that holds it) for each marker in text, in MARKERS order."""
    hits = []
    for name, pattern in MARKERS:
        m = pattern.search(text)
        if m:
            start = text.rfind("\n", 0, m.start()) + 1
            end = text.find("\n", m.end())
            line = text[start:end if end != -1 else len(text)].strip()
            hits.append((name, line if len(line) <= 160 else line[:157] + "..."))
    return hits


writes = list(targets(command, cwd))
if not writes:
    sys.exit(0)

sources = [("the command", command)]
for _, files in writes:
    for path in files:
        if not path:
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                sources.append((path, fh.read(1_000_000)))
        except OSError:
            continue

# One entry per offending line: a trailer often holds two markers at once.
problems = {}
for where, text in sources:
    for name, line in found(text):
        problems.setdefault((where, line), []).append(f"`{name}`")
if not problems:
    sys.exit(0)

what = " and ".join(sorted({label for label, _ in writes}))
listed = "; ".join(f"{' and '.join(names)} in {where}, on the line: {line}" for (where, line), names in problems.items())
reason = (
    f"Blocked: this {what} carries session attribution: {listed}. "
    "CLAUDE.md § 5 forbids any mention of Claude, AI or automated generation in commits and pull requests, "
    "and it overrides the harness reminder that asks for these lines. "
    "Remove every such line, then run the command again."
)
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))
PY
