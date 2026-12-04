#!/bin/bash
# PreToolUse gate: a destructive shell command needs an explicit go in Spanish
# or English from one of the last few human messages.
#
# Covers what the global rules call "can't cheaply undo" on the shell: rm and
# unlink, find -delete / -exec rm, rsync --delete, shred, truncate, dd of=,
# diskutil erase, and the git commands that throw away uncommitted work
# (reset --hard, clean -f, checkout/restore of paths, stash drop/clear,
# branch -D). ssh, bash -c and xargs payloads are read the same way.
#
# Session scratch is exempt: rm whose every target sits under a claude-*
# temporary directory, or strictly inside realpath($TMPDIR), passes, because
# that space is disposable by design. $TMPDIR itself, a `..` out of it and a
# symlink in it that points elsewhere are still gated.
# A folder the same command made there with `d=$(mktemp -d)` passes as `$d`
# alone: `$d/x` stays gated, since it is `/x` should mktemp fail.
# So is `git branch -D` of a local branch checked out nowhere whose every
# commit `git cherry` marks `-` against develop, main or master: its work is
# already there, and a rebase merge leaves -D as the only way to remove it.
# Anything the gate cannot resolve (a $variable, a ~user path) counts as
# outside scratch, so the gate errs towards asking.
#
# Files the session made are its own too: a Write of a new file, a `> f`
# redirect, a cp target, and an untracked, unignored file of a repository born
# after the transcript's first record, which is what a generator it ran writes.
#
# The go word must name the deletion (borra, elimina, delete, remove, descarta,
# discard, reset): a bare "sí" cannot tell which batch it approves. A later
# veto ("no borres", "don't delete") cancels it. Before this gate the global
# rules said destructive Bash had no mechanical control at all.
set -uo pipefail
input=$(cat)
HOOKS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INPUT="$input" HOOKS_DIR="$HOOKS_DIR" python3 - <<'PY'
import json, os, re, shlex, sys, unicodedata
sys.path.insert(0, os.environ["HOOKS_DIR"])
from lib_transcript import human_turns, is_orca_bot

try:
    call = json.loads(os.environ["INPUT"])
except Exception:
    sys.exit(0)
if call.get("tool_name") != "Bash":
    sys.exit(0)
command = (call.get("tool_input") or {}).get("command", "") or ""
cwd = call.get("cwd") or os.getcwd()
transcript = call.get("transcript_path", "")

SCRATCH = re.compile(r"^(/private)?/tmp/claude-[^/]+/.+")
# The system's temporary folder is disposable too: the reviewers, the retro and
# the tests make their detached worktrees and probes there with mktemp, and the
# operating system clears it. Only a path strictly inside it counts.
SYSTEM_TMP = os.path.realpath(os.environ.get("TMPDIR") or "/nonexistent-tmpdir").rstrip("/")
WRAPPERS = {"sudo", "command", "exec", "nohup", "time", "nice", "env"}
SEPARATORS = {";", "&&", "||", "|", "&", "\n"}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?^\s*\2\s*$", re.S | re.M)
REDIRECT = re.compile(r"^\d*(>>?|<|>&|&>)")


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
    # A heredoc body is data (a commit message, a file being written), not commands.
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


def in_scratch(path, here):
    if not path or "$" in path or "`" in path or MADE in path or path.startswith("~"):
        return False
    full = os.path.normpath(path if path.startswith("/") else os.path.join(here, path))
    real = os.path.realpath(full)
    return bool(SCRATCH.match(full)) or (len(SYSTEM_TMP) > 1 and real.startswith(SYSTEM_TMP + "/") and real != SYSTEM_TMP)


def operands(args):
    out, done, skip = [], False, False
    for a in args:
        if skip:
            skip = False
        elif REDIRECT.match(a):
            skip = REDIRECT.match(a).end() == len(a)  # "2>" alone: the target follows
        elif not done and a == "--":
            done = True
        elif done or not a.startswith("-"):
            out.append(a)
    return out


def classify(seg, remote, here):
    """Return a label for a destructive segment, or None."""
    seg = strip_prefix(seg)
    if not seg:
        return None
    prog = os.path.basename(seg[0])
    args = seg[1:]

    if prog in ("ssh",):
        # ssh [opts] host cmd...: the remote command is what runs.
        rest, i = args, 0
        while i < len(rest) and rest[i].startswith("-"):
            i += 2 if re.fullmatch(r"-[bcDEeFIiJLlmOopQRSWw]", rest[i]) else 1
        payload = " ".join(rest[i + 1:])
        return check(payload, remote=True, here=here) if payload else None
    if prog in ("bash", "sh", "zsh") and "-c" in args:
        idx = args.index("-c")
        return check(args[idx + 1], remote, here) if idx + 1 < len(args) else None
    if prog == "xargs":
        inner = [a for a in args if not a.startswith("-")]
        if inner and os.path.basename(inner[0]) in ("rm", "unlink", "shred"):
            return f"a bulk delete through xargs ({inner[0]})"
        return None

    if prog in ("rm", "unlink", "rmdir"):
        targets = operands(args)
        if not remote and targets and all(
                made_in_scratch(t, here) or in_scratch(t, here) or own(resolve(t, here)) for t in targets):
            return None
        shown = ", ".join(targets[:3]) + (" ..." if len(targets) > 3 else "")
        shown = shown.replace(MADE, "").replace(MADE_END, "")
        where = "on a remote host" if remote else "outside session scratch"
        return f"a delete {where} ({prog} {shown})"
    if prog == "find" and ("-delete" in args or any(
            a == "-exec" and i + 1 < len(args) and os.path.basename(args[i + 1]) in ("rm", "unlink", "shred")
            for i, a in enumerate(args))):
        roots = operands(args)[:1]
        if not remote and roots and in_scratch(roots[0], here):
            return None
        return "a bulk delete through find"
    if prog == "rsync" and any(a.startswith("--delete") or a.startswith("--remove-source-files") for a in args):
        return "an rsync that deletes files"
    if prog in ("shred", "truncate"):
        return f"a destructive {prog}"
    if prog == "dd" and any(a.startswith("of=") for a in args):
        return "a dd write to a file or device"
    if prog == "diskutil" and args and re.match(r"(?i)(erase|zero|randomdisk|secureerase|partitiondisk|reformat)", args[0]):
        return f"a disk erase (diskutil {args[0]})"
    if prog == "git":
        # Skip global options such as -C dir to reach the subcommand.
        i, repo = 0, here
        while i < len(args) and args[i].startswith("-"):
            if args[i] == "-C" and i + 1 < len(args):
                repo = resolve(args[i + 1], here) or "~unknown"
            i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree") else 1
        sub, rest = (args[i], args[i + 1:]) if i < len(args) else ("", [])
        if sub == "reset" and "--hard" in rest:
            return "a git reset --hard, which discards uncommitted work"
        if sub == "clean" and any(re.match(r"^-[a-zA-Z]*f", a) or a == "--force" for a in rest):
            return "a git clean, which deletes untracked files"
        if sub == "checkout" and "--" in rest and rest.index("--") < len(rest) - 1:
            return "a git checkout of paths, which discards their changes"
        if sub == "checkout" and rest[:1] == ["."]:
            return "a git checkout of paths, which discards their changes"
        if sub == "restore" and "--staged" not in rest and operands(rest):
            return "a git restore, which discards working-tree changes"
        if sub == "stash" and rest[:1] in (["drop"], ["clear"]):
            return f"a git stash {rest[0]}"
        forced = "--force" in rest or "-f" in rest
        if sub == "branch" and ("-D" in rest or ("--delete" in rest and forced) or ("-d" in rest and forced)):
            if not remote and already_merged(operands(rest), repo):
                return None
            return "a forced git branch delete"
    return None


BASES = ("develop", "main", "master")


def git(repo, *args):
    import subprocess
    try:
        proc = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def already_merged(branches, repo):
    """True when every branch is local, checked out nowhere, and its work is in a base.

    A rebase merge rewrites the hashes, so `git branch -d` refuses a branch whose
    work is already on develop and only -D removes it. `git cherry` compares
    patches rather than hashes: with no `+` line against develop, main or master
    (local or origin), deleting the branch loses no commit.
    """
    if not branches or not repo or repo.startswith("~") or not os.path.isdir(repo):
        return False
    listed = git(repo, "worktree", "list", "--porcelain")
    if listed is None:
        return False
    checked_out = {l.split(" ", 1)[1].strip() for l in listed.splitlines() if l.startswith("branch ")}
    bases = [r for b in BASES for r in (b, "origin/" + b)
             if git(repo, "rev-parse", "--verify", "--quiet", r + "^{commit}") is not None]
    if not bases:
        return False
    for name in branches:
        if "$" in name or "`" in name or name.startswith("-"):
            return False
        ref = "refs/heads/" + name
        if ref in checked_out or git(repo, "rev-parse", "--verify", "--quiet", ref) is None:
            return False
        if not any((out := git(repo, "cherry", base, ref)) is not None
                   and not any(l.startswith("+") for l in out.splitlines())
                   for base in bases):
            return False
    return True


ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
VAR_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-[^}]*)?\}|\$([A-Za-z_][A-Za-z0-9_]*)")


# `d=$(mktemp -d)`, the whole segment and with nothing nested: the one
# substitution whose value the gate can name without running it.
SUBSTITUTION = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(?:\$\(([^()`]*)\)|`([^()`]*)`)$")
# A value that stands for the path mktemp made. It passes only as the whole
# target of an rm: with anything after it, it is a path under a variable that
# is empty when mktemp fails, and `rm -rf $d/x` is then `rm -rf /x`.
MADE, MADE_END = "\x1fmktemp:", "\x1e"


def expand(tok, known):
    """Substitute variables assigned earlier in the same command; leave the rest."""
    return VAR_REF.sub(lambda m: known.get(m.group(1) or m.group(2), m.group(0)), tok)


def mktemp_path(words, known, here):
    """The path a mktemp call makes, its random part left as written, or None."""
    if words[:1] != ["mktemp"]:
        return None
    tmp, base, template, i = known.get("TMPDIR"), None, None, 1
    while i < len(words):
        word = words[i]
        if re.fullmatch(r"-[dqu]+|--directory|--quiet|--dry-run", word):
            pass
        elif word in ("-t", "-p") and i + 1 < len(words):
            i += 1
            if word == "-p":
                base = words[i]
            elif "/" in words[i]:
                return None
            else:
                base = tmp
        elif word == "--tmpdir":
            base = tmp
        elif word.startswith("--tmpdir="):
            base = word[len("--tmpdir="):]
        elif word.startswith("-") or template is not None:
            return None
        else:
            template = word
        i += 1
    if template is None or (base is not None and "/" not in template):
        base = base if base is not None else tmp
        if not base:
            return None
        template = base.rstrip("/") + "/" + (template or "tmp.XXXXXXXX")
    return resolve(expand(template, known), here)


def made_in_scratch(target, here):
    """True for `$d` alone, where the same command made d with mktemp in scratch."""
    if not (target.startswith(MADE) and target.endswith(MADE_END) and target.count(MADE) == 1):
        return False
    return in_scratch(target[len(MADE):-len(MADE_END)], here)


def walk(text, here):
    """Yield (segment, directory it runs in), with assignments and cd applied."""
    known = {"TMPDIR": os.environ["TMPDIR"]} if os.environ.get("TMPDIR") else {}
    for seg in segments(text):
        body = seg[1:] if seg[:1] == ["export"] else seg
        made = SUBSTITUTION.match(" ".join(body))
        if made:
            # `d=$(mktemp -d); …; rm -rf $d`: 199 commands were refused for
            # removing the folder they had just made (4 Dec). Any other
            # substitution leaves the variable unresolved, so it is gated.
            inner = made.group(2) if made.group(2) is not None else made.group(3)
            path = mktemp_path(inner.split(), known, here)
            known[made.group(1)] = MADE + path + MADE_END if path else "$" + made.group(1)
            continue
        for t in body:
            # `d=$(echo /Users/me)` is two words, so it is no plain assignment
            # below; without this, $d kept the value of an earlier `d=…`.
            if not ASSIGN.match(t):
                break
            name, value = ASSIGN.match(t).groups()
            if "$(" in value or "`" in value:
                known[name] = "$" + name
        if body and all(ASSIGN.match(t) for t in body):
            # `S=/tmp/claude-x/scratchpad; rm -rf $S/out` resolves S. A value
            # that itself holds an unknown $var stays unresolved, so it is gated.
            for t in body:
                name, value = ASSIGN.match(t).groups()
                known[name] = expand(value, known)
            continue
        seg = strip_prefix([expand(t, known) for t in seg])
        if seg[:1] == ["cd"]:
            # Track `cd dir && rm x` so a relative target resolves where it runs.
            target = home(seg[1] if len(seg) > 1 else "~")
            unknown = target.startswith("~") or "$" in target or MADE in target
            here = "~unknown" if unknown else os.path.normpath(os.path.join(here, target))
            continue
        yield seg, here


def check(text, remote=False, here=None):
    for seg, where in walk(text, here or cwd):
        label = classify(seg, remote, where)
        if label:
            return label
    return None


def home(path):
    """Expand `~` and `~/...` from $HOME; a ~user path stays as it is."""
    if (path == "~" or path.startswith("~/")) and os.environ.get("HOME", "").startswith("/"):
        return os.environ["HOME"].rstrip("/") + path[1:]
    return path


def resolve(path, here):
    path = home(path or "")
    if not path or "$" in path or "`" in path or MADE in path or path.startswith("~") or here.startswith("~"):
        return None
    return os.path.normpath(path if path.startswith("/") else os.path.join(here, path))


def own(path):
    """True when the session made this file, by its own hand or through a tool it ran."""
    return bool(path) and (path in created() or born_untracked(path))


OUT_REDIRECT = re.compile(r"^(?:1?>|&>)(?!>)(.*)$")
_created = None


def created():
    """Absolute paths this session created: Write of a new file, `> f`, cp targets.

    A file the session made is its own scratch, so removing it needs no go. A
    Write that overwrote an existing file does not count: its result says
    "updated", not "created". The cost is one transcript read, paid only when an
    rm would otherwise be blocked.
    """
    global _created
    if _created is not None:
        return _created
    _created = set()
    write_paths, results = {}, set()
    try:
        fh = open(transcript, encoding="utf-8", errors="replace")
    except OSError:
        return _created
    with fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            content = (rec.get("message") or {}).get("content") if isinstance(rec, dict) else None
            if not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_result":
                    text = b.get("content")
                    text = text if isinstance(text, str) else json.dumps(text)
                    if "File created successfully" in text:
                        results.add(b.get("tool_use_id"))
                    continue
                if b.get("type") != "tool_use" or not isinstance(b.get("input"), dict):
                    continue
                if b.get("name") == "Write" and isinstance(b["input"].get("file_path"), str):
                    write_paths[b.get("id")] = os.path.normpath(b["input"]["file_path"])
                elif b.get("name") == "Bash":
                    _created |= made_by(b["input"].get("command", "") or "", rec.get("cwd") or cwd)
    _created |= {p for tid, p in write_paths.items() if tid in results}
    # The command under review can create and remove in one go:
    # `... > .pr-body.md && gh pr create ... && rm .pr-body.md`.
    _created |= made_by(command, cwd)
    return _created


_started = False


def started():
    """Epoch seconds of the transcript's first timestamped record, or None."""
    global _started
    if _started is not False:
        return _started
    _started = None
    from datetime import datetime
    try:
        with open(transcript, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    stamp = json.loads(line).get("timestamp")
                except (ValueError, AttributeError):
                    continue
                if isinstance(stamp, str) and stamp:
                    _started = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
                    break
    except (OSError, ValueError):
        pass
    return _started


def born_untracked(path):
    """True for an untracked, unignored file born after the session began.

    Covers what a tool the session ran writes, such as the migration and
    snapshot `drizzle-kit generate` leaves. A tracked or ignored file, one born
    before the transcript's first record, a directory, and anything on a system
    without a birth time stay gated.
    """
    start = started()
    try:
        info = os.lstat(path)
    except OSError:
        return False
    born = getattr(info, "st_birthtime", None)
    if start is None or born is None or born <= start or not os.path.isfile(path):
        return False
    folder, name = os.path.split(path)
    listed = git(folder, "--literal-pathspecs", "ls-files", "--others", "--exclude-standard", "-z", "--", name)
    return listed is not None and name in listed.split("\0")


def made_by(cmd, here):
    """Paths a shell command creates through `> f` or as a cp destination."""
    out = set()
    for seg, where in walk(cmd, here):
        targets = []
        for i, tok in enumerate(seg):
            m = OUT_REDIRECT.match(tok)
            if m:
                targets.append(m.group(1) or (seg[i + 1] if i + 1 < len(seg) else ""))
        # cp only: after `mv mine dest`, dest holds the user's original.
        if seg and os.path.basename(seg[0]) == "cp":
            ops = operands(seg[1:])
            if len(ops) == 2:
                targets.append(ops[1])
        for t in targets:
            full = resolve(t, where)
            if full and not full.startswith("/dev/"):
                out.add(full)
    return out


label = check(command)
if not label:
    sys.exit(0)

# In an Orca bot run the user turns are Orca's and the waking event's words, so
# a "delete" there is nobody's go. Scratch and files the run made stay exempt.
if is_orca_bot(cwd, transcript):
    reason = (
        f"Blocked: this is {label}, and this is an Orca bot run, which reads and drafts only. "
        "Its user turns are written by Orca and by the event that woke it, so no deletion word counts here. "
        "Leave the exact command in the bot's chat for Jhan Carlos to run."
    )
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))
    sys.exit(0)


def fold(s):
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")


WINDOW = 3
GO = r"(borr\w*|elimin\w*|delet\w*|remov\w*|descart\w*|discard\w*|wipe\w*|purg\w*|reset\w*)"
NEG = r"\b(no|don'?t|do not|never|nunca|sin|stop|ni)\s+(\w+\s+){0,2}" + GO + r"\b"

turns = [fold(t) for t in human_turns(transcript)][-WINDOW:]
go_at = None
for i, t in enumerate(turns):
    neg = re.search(NEG, t)
    pos = list(re.finditer(r"\b" + GO + r"\b", t))
    if pos and not (neg and len(pos) == 1):
        go_at = i
if go_at is not None and not any(re.search(NEG, t) for t in turns[go_at + 1:]):
    sys.exit(0)

reason = (
    f"Blocked: this is {label}, and none of the last {WINDOW} human messages authorises a deletion. "
    "Show the count of what goes, a 2-3 item sample and how each was verified safe, then stop and ask "
    "for a reply that names the action (borra / elimina / delete / descarta). A bare 'sí' does not count. "
    "Work in session scratch (/tmp/claude-*) and in $TMPDIR is exempt."
)
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))
PY
