"""Shared transcript reader for the consent and reply-length gates.

Claude Code writes the session transcript as JSONL. Human turns are records with
type "user" whose message content is a string or text blocks; tool results are
also type "user" but carry tool_result blocks and a toolUseResult key. Assistant
turns are type "assistant" with text and tool_use blocks.
"""
import json
import re

TAG_RE = re.compile(
    r"<(system-reminder|local-command-stdout|command-name|command-message|command-args|local-command-caveat)>.*?</\1>",
    re.S,
)
# A quoted reply from the app arrives prefixed with an HTML comment. Left in
# place it makes the turn look like markup, and _is_human drops it, so a go
# word inside a quoted reply was invisible to the consent gate (10 Sep).
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
FENCE_RE = re.compile(r"```.*?```", re.S)
# A markdown table is the content itself, the way a code block is: the gate's
# own message allows a list, yet every cell and every pipe counted as prose, so
# a six-row table blew the budget before a word of prose was written (24 Sep).
# Two or more consecutive lines starting with a pipe, so a stray line is safe.
TABLE_RE = re.compile(r"(?:^[ \t]*\|[^\n]*\n?){2,}", re.M)


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(parts) if parts else None
    return None


def _records(path):
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return
    with fh:
        for line in fh:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def _is_human(rec):
    if rec.get("type") != "user" or rec.get("isSidechain") or rec.get("isMeta"):
        return False
    if "toolUseResult" in rec:
        return False
    c = (rec.get("message") or {}).get("content")
    if isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
        return False
    t = _text(c)
    if t is None:
        return False
    t = COMMENT_RE.sub("", TAG_RE.sub("", t)).strip()
    return bool(t) and not t.startswith("<")


def _is_bang_command(rec):
    """A "! <command>" Jhan Carlos ran in the prompt. Not a human turn for consent."""
    if rec.get("type") != "user" or rec.get("isSidechain"):
        return False
    t = _text((rec.get("message") or {}).get("content"))
    return bool(t) and t.lstrip().startswith("<bash-input>")


def _queued_human(rec):
    """A message Jhan Carlos sent mid-turn arrives as a queued_command attachment."""
    if rec.get("type") != "attachment":
        return None
    a = rec.get("attachment") or {}
    if a.get("type") == "queued_command" and (a.get("origin") or {}).get("kind") == "human":
        # A queued message with a pasted image carries its prompt as content
        # blocks, not a string; .strip() on the list crashed every gate (11 Oct).
        return (_text(a.get("prompt")) or "").strip() or None
    return None


# An Orca bot runs in ~/.orca/bots/<name>, and its transcripts live under a
# project folder named after it. Orca writes its own instructions, the
# automation's prompt and the text of the GitHub, Slack or mail event that woke
# the run as user turns, so a go word there may be someone else's (20 Nov).
BOT_CWD_RE = re.compile(r"/\.orca/bots/[^/]+(/|$)")
BOT_TRANSCRIPT_RE = re.compile(r"-orca-bots-[^/]+/")


def is_orca_bot(cwd, transcript):
    """True in an Orca bot run, where no user turn is Jhan Carlos's word."""
    return bool(BOT_CWD_RE.search(cwd or "") or BOT_TRANSCRIPT_RE.search(transcript or ""))


def human_turns(path):
    """Return every human message in order, oldest first."""
    out = []
    for rec in _records(path):
        queued = _queued_human(rec)
        if queued:
            out.append(queued)
        elif _is_human(rec):
            out.append(COMMENT_RE.sub("", TAG_RE.sub("", _text(rec["message"]["content"]))).strip())
    return out


def _opens_turn(rec):
    """A turn nobody typed: a task notification, as a user turn or queued."""
    if rec.get("type") == "attachment":
        return (rec.get("attachment") or {}).get("type") == "queued_command"
    if rec.get("type") != "user" or rec.get("isSidechain") or rec.get("isMeta"):
        return False
    if "toolUseResult" in rec:
        return False
    c = (rec.get("message") or {}).get("content")
    return not (isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c))


def _calls_tool(rec):
    c = (rec.get("message") or {}).get("content")
    return isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_use" for b in c)


def last_turns(path):
    """Return (last_human_text, the_reply_to_it).

    The reply is the text after the turn's last tool call, with fenced code
    blocks and markdown tables removed so a requested command, snippet or table
    does not count as prose. Text before a tool call is narration, not the
    reply. A turn a task notification opened answers no human message, so it
    returns (None, ""): of 656 bounces up to 3 Dec, 462 were such turns, and
    counting only the reply left 144 (4 Dec).
    """
    human = None
    by_human = False
    assistant = []
    for rec in _records(path):
        queued = _queued_human(rec)
        if _is_bang_command(rec):
            # A reply to "! <command>" output is a turn of its own. It keeps
            # the last human message as its measure, but not the prose of the
            # turn before it, which had been counted again (2 Nov).
            assistant = []
        elif queued:
            human = queued
            by_human = True
            assistant = []
        elif _is_human(rec):
            human = COMMENT_RE.sub("", TAG_RE.sub("", _text(rec["message"]["content"]))).strip()
            by_human = True
            assistant = []
        elif _opens_turn(rec):
            by_human = False
            assistant = []
        elif rec.get("type") == "assistant" and not rec.get("isSidechain"):
            if _calls_tool(rec):
                assistant = []
            else:
                t = _text((rec.get("message") or {}).get("content"))
                if t:
                    assistant.append(t)
    if not by_human:
        return None, ""
    prose = TABLE_RE.sub("", FENCE_RE.sub("", "\n".join(assistant)))
    return human, prose


def words(s):
    return len(re.findall(r"\S+", s or ""))
