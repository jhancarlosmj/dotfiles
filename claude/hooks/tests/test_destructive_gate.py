"""Tests for destructive-gate.sh: destructive shell commands need a named go.

Run: python3 -I -m unittest discover -s claude/hooks/tests
"""

import json
import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

GATE = Path(__file__).resolve().parent.parent / "destructive-gate.sh"
SCRATCH = "/private/tmp/claude-501/-Users-me/session/scratchpad"
# The gate reads $TMPDIR, so every run gets one fixed here rather than the machine's.
SYSTEM_TMP = None
UNSET = object()


def setUpModule():
    global SYSTEM_TMP
    SYSTEM_TMP = tempfile.mkdtemp(prefix="gate-tmpdir-")


def tearDownModule():
    subprocess.run(["rm", "-rf", SYSTEM_TMP], check=True)


def human(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def tool_call(name, tool_input, result, cwd="/Users/me/project", call_id="t1"):
    """An assistant tool call and its result, as the transcript records them."""
    return [
        {"type": "assistant", "cwd": cwd, "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": call_id, "name": name, "input": tool_input}]}},
        {"type": "user", "cwd": cwd, "toolUseResult": {}, "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call_id, "content": result}]}},
    ]


def stamp(when):
    """A first transcript record carrying the session's start time, in epoch seconds."""
    iso = datetime.fromtimestamp(when, timezone.utc).isoformat().replace("+00:00", "Z")
    return {"type": "system", "timestamp": iso}


def run_gate(command, said=(), cwd="/Users/me/project", tool="Bash", history=(), tmpdir=None,
             home=None, start=None):
    """Return the deny reason, or None when the command is allowed.

    tmpdir is the $TMPDIR the gate sees: SYSTEM_TMP by default, UNSET to drop it.
    home is its $HOME; start, in epoch seconds, stamps the transcript's first record.
    """
    env = dict(os.environ)
    env.pop("TMPDIR", None)
    if tmpdir is not UNSET:
        env["TMPDIR"] = tmpdir or SYSTEM_TMP
    if home:
        env["HOME"] = home
    with tempfile.TemporaryDirectory() as tmp:
        transcript = Path(tmp) / "t.jsonl"
        records = ([stamp(start)] if start is not None else []) + [human(t) for t in said] + list(history)
        transcript.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
        payload = {
            "tool_name": tool,
            "tool_input": {"command": command},
            "cwd": cwd,
            "transcript_path": str(transcript),
        }
        proc = subprocess.run(
            ["bash", str(GATE)], input=json.dumps(payload),
            capture_output=True, text=True, timeout=15, check=True, env=env,
        )
    if not proc.stdout.strip():
        return None
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    return out["permissionDecisionReason"]


class DetectionTest(unittest.TestCase):
    def assertBlocked(self, command, **kw):
        self.assertIsNotNone(run_gate(command, **kw), command)

    def assertAllowed(self, command, **kw):
        self.assertIsNone(run_gate(command, **kw), command)

    def test_blocks_deletes_outside_scratch(self):
        for cmd in [
            "rm -rf ~/Movies/old",
            "rm notes.md",
            "cd /Volumes/NAS && rm -r Fotos",
            "sudo rm -f /etc/hosts",
            "/bin/rm x",
            "unlink ~/a",
            "find ~/Downloads -name '*.mkv' -delete",
            "find . -type f -exec rm {} +",
            "ls | xargs rm",
            "rsync -a --delete src/ /Volumes/NAS/dst/",
            "ssh minipc 'rm -rf /srv/media/old'",
            "bash -c 'rm -rf build'",
            "shred -u secret.txt",
            "dd if=/dev/zero of=/dev/disk4",
            "diskutil eraseDisk APFS X disk4",
            "rm -rf $DIR",
            "rm -rf /private/tmp/claude-501",
        ]:
            self.assertBlocked(cmd)

    def test_blocks_git_commands_that_discard_work(self):
        for cmd in [
            "git reset --hard HEAD~1",
            "git -C ~/repo clean -fdx",
            "git checkout -- src/app.ts",
            "git checkout .",
            "git restore src/app.ts",
            "git stash drop",
            "git branch -D feature",
            "git branch --delete --force feature",
        ]:
            self.assertBlocked(cmd)

    def test_allows_session_scratch(self):
        self.assertAllowed(f"rm -rf {SCRATCH}/repo")
        self.assertAllowed(f"rm -f {SCRATCH}/a.txt 2>/dev/null")
        self.assertAllowed(f"cd {SCRATCH} && rm -rf repo out.tsv")
        self.assertAllowed("rm -rf repo", cwd=SCRATCH)
        self.assertAllowed(f"find {SCRATCH}/old -delete")

    def test_resolves_variables_assigned_in_the_same_command(self):
        self.assertAllowed(f"S={SCRATCH}; rm -rf $S/out ${{S}}/b")
        self.assertAllowed(f"export SP={SCRATCH}/apk; cd $SP && rm -f *.apk")
        self.assertBlocked("S=~/Movies; rm -rf $S/old")
        self.assertBlocked(f"S=$HOME/x; rm -rf $S")
        self.assertBlocked("rm -rf $UNSET/old")

    def test_scratch_escape_is_blocked(self):
        self.assertBlocked(f"rm -rf {SCRATCH}/../../../../Users/me")
        self.assertBlocked(f"rm -rf {SCRATCH}/a ~/b")

    def test_allows_safe_commands(self):
        for cmd in [
            "ls -la",
            "git status --porcelain",
            "git restore --staged src/app.ts",
            "git branch -d merged",
            'git commit -m "rm the old flag"',
            "grep -rn 'rm -rf' scripts",
            "echo done; trash ~/old.txt",
            "cat > notes.md <<'EOF'\nrm -rf / is the classic mistake\nEOF",
        ]:
            self.assertAllowed(cmd)

    def test_ignores_other_tools(self):
        self.assertAllowed("rm -rf ~", tool="Read")


class SystemTmpTest(unittest.TestCase):
    """A path strictly inside realpath($TMPDIR) is scratch; the folder itself is not."""

    def setUp(self):
        # macOS hands out /var/folders/.../T/, a symlink into /private/var.
        self.tmp = SYSTEM_TMP + "/"
        self.real = os.path.realpath(SYSTEM_TMP)
        self.outside = tempfile.mkdtemp(prefix="gate-outside-")
        self.addCleanup(subprocess.run, ["rm", "-rf", self.outside], check=True)

    def test_allows_a_literal_path_inside_tmpdir(self):
        self.assertIsNone(run_gate(f"rm -rf {self.tmp}x"))

    def test_allows_the_resolved_form_of_tmpdir(self):
        self.assertIsNone(run_gate(f"rm -rf {self.real}/x"))

    def test_allows_tmpdir_variable(self):
        self.assertIsNone(run_gate('rm -rf "$TMPDIR/x"'))
        self.assertIsNone(run_gate('rm -rf "${TMPDIR}/x"'))
        self.assertIsNone(run_gate('cd "$TMPDIR" && rm -rf x'))

    def test_allows_tmpdir_with_a_default(self):
        self.assertIsNone(run_gate('rm -rf "${TMPDIR:-/tmp}/x"'))

    def test_blocks_tmpdir_itself(self):
        self.assertIsNotNone(run_gate('rm -rf "$TMPDIR"'))
        self.assertIsNotNone(run_gate("rm -rf $TMPDIR/"))
        self.assertIsNotNone(run_gate(f"rm -rf {self.real}"))

    def test_blocks_an_escape_from_tmpdir(self):
        self.assertIsNotNone(run_gate('rm -rf "$TMPDIR/../x"'))

    def test_blocks_a_symlink_in_tmpdir_that_points_outside(self):
        link = Path(SYSTEM_TMP) / "link"
        link.symlink_to(self.outside)
        self.addCleanup(link.unlink)
        self.assertIsNotNone(run_gate(f"rm -rf {link}/"))
        self.assertIsNotNone(run_gate('rm -rf "$TMPDIR/link/x"'))

    def test_blocks_a_file_in_home(self):
        self.assertIsNotNone(run_gate("rm ~/.aws/credentials"))
        self.assertIsNotNone(run_gate(f"rm {Path.home() / '.aws' / 'credentials'}"))
        self.assertIsNotNone(run_gate(f'rm -f "$TMPDIR/x" {Path.home() / ".netrc"}'))

    def test_blocks_tmpdir_paths_when_tmpdir_is_unset(self):
        self.assertIsNotNone(run_gate('rm -rf "$TMPDIR/x"', tmpdir=UNSET))
        self.assertIsNotNone(run_gate('rm -rf "${TMPDIR:-/tmp}/x"', tmpdir=UNSET))
        self.assertIsNotNone(run_gate("rm -rf /tmp/x", tmpdir="/"))

    def test_an_unknown_variable_with_a_default_stays_gated(self):
        self.assertIsNotNone(run_gate('rm -rf "${UNSET:-$TMPDIR}/x"'))

    def test_reason_names_tmpdir_as_exempt(self):
        self.assertIn("$TMPDIR", run_gate("rm -rf ~/Movies/old"))


class SessionCreatedTest(unittest.TestCase):
    def test_file_the_session_wrote_new_can_be_removed(self):
        history = tool_call("Write", {"file_path": "/Users/me/project/.pr-body.md", "content": "x"},
                            "File created successfully at: /Users/me/project/.pr-body.md")
        self.assertIsNone(run_gate("rm .pr-body.md", history=history))

    def test_file_the_session_overwrote_is_still_gated(self):
        history = tool_call("Write", {"file_path": "/Users/me/project/README.md", "content": "x"},
                            "The file /Users/me/project/README.md has been updated successfully.")
        self.assertIsNotNone(run_gate("rm README.md", history=history))

    def test_cp_and_redirect_targets_count_as_created(self):
        history = tool_call("Bash", {"command": "cp .env.example .env && echo hi > out.txt"}, "hi")
        self.assertIsNone(run_gate("rm .env out.txt", history=history))
        self.assertIsNotNone(run_gate("rm .env.example", history=history))

    def test_create_and_remove_in_the_same_command(self):
        cmd = "cat > .pr-body.md <<'EOF'\nBody\nEOF\ngh pr create --body-file .pr-body.md && rm .pr-body.md"
        self.assertIsNone(run_gate(cmd))

    def test_mv_destination_is_not_treated_as_created(self):
        history = tool_call("Bash", {"command": "mv ~/notes.md /Users/me/project/n.md"}, "")
        self.assertIsNotNone(run_gate("rm n.md", history=history))

    def test_one_unknown_target_keeps_the_gate(self):
        history = tool_call("Bash", {"command": "echo x > a.txt"}, "")
        self.assertIsNotNone(run_gate("rm a.txt b.txt", history=history))

    def test_cd_to_home_resolves_a_redirect_target(self):
        with tempfile.TemporaryDirectory() as home:
            for made, removed in [
                ("cd ~/x && printf x > f", "rm ~/x/f"),
                ("cd ~/bot && printf x > q/1.md", "rm ~/bot/q/1.md"),
                ("cd ~ && printf x > f", f"rm {home}/f"),
                ("cd /elsewhere && printf x > f", "rm /elsewhere/f"),
            ]:
                history = tool_call("Bash", {"command": made}, "")
                self.assertIsNone(run_gate(removed, history=history, home=home), made)

    def test_cd_to_another_users_home_stays_gated(self):
        with tempfile.TemporaryDirectory() as home:
            history = tool_call("Bash", {"command": "cd ~other/x && printf x > f"}, "")
            self.assertIsNotNone(run_gate("rm ~other/x/f", history=history, home=home))
            self.assertIsNotNone(run_gate("rm ~/x/f", history=history, home=home))


class UntrackedFileTest(unittest.TestCase):
    """An untracked, unignored file born after the transcript's first record is the session's own."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = str(Path(self.tmp.name) / "repo")
        self.git("init", "-q", "-b", "main", self.repo, cwd=self.tmp.name)
        self.write(".gitignore", "*.log\n")
        self.git("add", ".gitignore")
        self.git("commit", "-q", "-m", "base")
        self.write("old.sql", "x")
        time.sleep(0.05)
        self.start = time.time()
        time.sleep(0.05)
        # What `drizzle-kit generate` writes, plus a committed and an ignored file,
        # all born after the session began.
        self.write("migrations/0025_supervision_time.sql", "x")
        self.write("migrations/meta/0025_snapshot.json", "{}")
        self.write("tracked.sql", "x")
        self.git("add", "tracked.sql")
        self.git("commit", "-q", "-m", "tracked")
        self.write("debug.log", "x")
        self.write("probe/zz-probe.spec.ts", "x")
        self.outside = Path(self.tmp.name) / "loose.txt"
        self.outside.write_text("x")

    def git(self, *args, cwd=None):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       cwd=cwd or self.repo, check=True, capture_output=True)

    def write(self, name, text):
        path = Path(self.repo) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def gate(self, command, cwd=None, start=UNSET):
        return run_gate(command, cwd=cwd or self.repo, start=self.start if start is UNSET else start)

    def test_allows_generated_migration_files(self):
        self.assertIsNone(self.gate(
            "rm migrations/0025_supervision_time.sql migrations/meta/0025_snapshot.json"))

    def test_allows_from_another_directory_and_by_absolute_path(self):
        self.assertIsNone(self.gate("rm meta/0025_snapshot.json", cwd=self.repo + "/migrations"))
        self.assertIsNone(self.gate(f"rm -f {self.repo}/probe/zz-probe.spec.ts", cwd="/"))
        self.assertIsNone(self.gate(f"cd {self.repo}/migrations && rm 0025_supervision_time.sql", cwd="/"))

    def test_blocks_a_committed_file(self):
        self.assertIsNotNone(self.gate("rm tracked.sql"))
        self.assertIsNotNone(self.gate("rm tracked.sql migrations/meta/0025_snapshot.json"))

    def test_blocks_an_ignored_file(self):
        self.assertIsNotNone(self.gate("rm debug.log"))

    def test_blocks_an_untracked_file_older_than_the_session(self):
        self.assertIsNotNone(self.gate("rm old.sql"))

    def test_blocks_a_new_file_outside_a_repository(self):
        self.assertIsNotNone(self.gate(f"rm {self.outside}"))

    def test_blocks_an_untracked_directory(self):
        self.assertIsNotNone(self.gate("rm -r migrations"))

    def test_blocks_when_the_transcript_has_no_start_time(self):
        self.assertIsNotNone(self.gate("rm migrations/meta/0025_snapshot.json", start=None))

    def test_blocks_when_the_session_began_after_the_file(self):
        self.assertIsNotNone(self.gate("rm migrations/meta/0025_snapshot.json", start=time.time() + 60))


class MergedBranchTest(unittest.TestCase):
    """`git branch -D` passes only when `git cherry` shows the work is already in a base."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = str(Path(self.tmp.name) / "repo")
        self.git("init", "-q", "-b", "develop", self.repo, cwd=self.tmp.name)
        self.commit("base")
        # A ticket branch rebase-merged into develop: same patches, new hashes.
        self.git("checkout", "-q", "-b", "ticket/1-merged")
        self.commit("one")
        self.git("checkout", "-q", "develop")
        self.git("cherry-pick", "ticket/1-merged")
        # A branch with a commit develop does not have.
        self.git("checkout", "-q", "-b", "ticket/2-open")
        self.commit("two")
        self.git("checkout", "-q", "develop")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args, cwd=None):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       cwd=cwd or self.repo, check=True, capture_output=True)

    def commit(self, name):
        (Path(self.repo) / name).write_text(name)
        self.git("add", name)
        self.git("commit", "-q", "-m", name)

    def test_allows_a_branch_whose_work_is_in_develop(self):
        self.assertIsNone(run_gate("git branch -D ticket/1-merged", cwd=self.repo))
        self.assertIsNone(run_gate(f'cd "{self.repo}" && git branch -D ticket/1-merged', cwd="/"))
        self.assertIsNone(run_gate(f"git -C {self.repo} branch -D ticket/1-merged", cwd="/"))

    def test_blocks_a_branch_with_unmerged_work(self):
        self.assertIsNotNone(run_gate("git branch -D ticket/2-open", cwd=self.repo))
        self.assertIsNotNone(run_gate("git branch -D ticket/1-merged ticket/2-open", cwd=self.repo))

    def test_blocks_a_branch_that_is_checked_out_or_missing(self):
        self.git("checkout", "-q", "ticket/1-merged")
        self.assertIsNotNone(run_gate("git branch -D ticket/1-merged", cwd=self.repo))
        self.assertIsNotNone(run_gate("git branch -D ticket/9-none", cwd=self.repo))

    def test_blocks_outside_a_repository_and_over_ssh(self):
        self.assertIsNotNone(run_gate("git branch -D ticket/1-merged", cwd=self.tmp.name))
        self.assertIsNotNone(run_gate("ssh host 'git branch -D ticket/1-merged'", cwd=self.repo))


class ApprovalTest(unittest.TestCase):
    CMD = "rm -rf ~/Movies/old"

    def test_named_go_in_spanish_or_english_allows(self):
        for said in ["sí, bórralos", "Elimina esos 3 ficheros", "ok, delete them", "descarta los cambios"]:
            self.assertIsNone(run_gate(self.CMD, said=[said]), said)

    def test_bare_yes_is_not_enough(self):
        self.assertIsNotNone(run_gate(self.CMD, said=["sí", "adelante"]))

    def test_veto_cancels_an_earlier_go(self):
        self.assertIsNotNone(run_gate(self.CMD, said=["borra la carpeta", "espera, no borres nada"]))
        self.assertIsNotNone(run_gate(self.CMD, said=["don't delete anything yet"]))

    def test_go_expires_after_three_turns(self):
        said = ["borra la carpeta", "otra cosa", "y esto", "y aquello"]
        self.assertIsNotNone(run_gate(self.CMD, said=said))

    def test_reason_explains_how_to_ask(self):
        reason = run_gate(self.CMD)
        self.assertIn("rm ~/Movies/old", reason)
        self.assertIn("sample", reason)


class MktempFolder(unittest.TestCase):
    """A folder the same command made with mktemp is the session's to remove.

    199 commands were refused up to 3 Dec for ending in `rm -rf $d` on a folder
    their own `d=$(mktemp -d)` had made under $TMPDIR, which the gate exempts
    but could not read through the variable.
    """

    def test_the_real_case_passes(self):
        cmd = "cd /tmp && d=$(mktemp -d) && cd $d && git init -q a; git -C $d/a log | head -2; rm -rf $d"
        self.assertIsNone(run_gate(cmd))

    def test_each_way_of_writing_the_variable_passes(self):
        for cmd in ('d=$(mktemp -d); rm -rf "$d"',
                    'd="$(mktemp -d)" && rm -rf ${d}',
                    "export W=$(mktemp -d) && rm -r $W",
                    "d=`mktemp -d`; rm -rf $d",
                    "d=$(mktemp -d -t probe); rm -rf $d",
                    'tmp=$(mktemp -d "${TMPDIR:-/tmp}/review.XXXXXX"); rm -rf "$tmp"',
                    'tmp=$(mktemp -d "$TMPDIR/review.XXXXXX"); rmdir "$tmp"',
                    f"f=$(mktemp {SCRATCH}/out.XXXXXX); rm $f"):
            self.assertIsNone(run_gate(cmd), cmd)

    def test_a_template_outside_scratch_stays_gated(self):
        for cmd in ("d=$(mktemp -d ~/probe.XXXXXX); rm -rf $d",
                    "d=$(mktemp -d /Users/me/probe.XXXXXX); rm -rf $d",
                    "d=$(mktemp -d probe.XXXXXX); rm -rf $d",
                    "d=$(mktemp -d -p /Users/me); rm -rf $d",
                    "d=$(mktemp -d --tmpdir=/Users/me); rm -rf $d",
                    'd=$(mktemp -d "$ELSEWHERE/x.XXXXXX"); rm -rf $d'):
            self.assertIsNotNone(run_gate(cmd), cmd)

    def test_without_tmpdir_it_stays_gated(self):
        self.assertIsNotNone(run_gate("d=$(mktemp -d); rm -rf $d", tmpdir=UNSET))
        self.assertIsNotNone(run_gate("TMPDIR=/Users/me; d=$(mktemp -d); rm -rf $d"))

    def test_a_path_under_the_variable_stays_gated(self):
        # Were mktemp to fail, `$d/x` would be `/x`; `$d` alone would be nothing.
        for cmd in ("d=$(mktemp -d); rm -rf $d/x",
                    "d=$(mktemp -d); rm -rf $d/*",
                    "d=$(mktemp -d); rm -rf $d/..",
                    'd=$(mktemp -d); rm -rf "$d"x',
                    "d=$(mktemp -d); cd $d && rm -rf x",
                    "d=$(mktemp -d); find $d -delete"):
            self.assertIsNotNone(run_gate(cmd), cmd)

    def test_a_path_under_the_variable_stays_gated_from_scratch(self):
        self.assertIsNotNone(run_gate("d=$(mktemp -d); rm -rf $d/x", cwd=SCRATCH))

    def test_another_command_in_the_substitution_stays_gated(self):
        for cmd in ("d=$(echo /Users/me/Documents); rm -rf $d",
                    "d=$(mktemp -d)/..; rm -rf $d",
                    "d=$(TMPDIR=/Users/me mktemp -d); rm -rf $d",
                    "d=$(mktemp -d; echo /Users/me); rm -rf $d",
                    "d=$(mktemp -d --frobnicate); rm -rf $d"):
            self.assertIsNotNone(run_gate(cmd), cmd)

    def test_a_later_assignment_replaces_the_folder(self):
        self.assertIsNotNone(run_gate("d=$(mktemp -d); d=/Users/me/Documents; rm -rf $d"))
        self.assertIsNotNone(run_gate("d=$(mktemp -d); d=$(echo /Users/me); rm -rf $d"))

    def test_a_substitution_replaces_an_earlier_scratch_value(self):
        # `d=$(echo` and `/Users/me)` are two words, so the second assignment
        # was not read and $d kept the scratch path of the first (4 Dec).
        cmd = f"d={SCRATCH}/a; d=$(echo /Users/me/Documents); rm -rf $d"
        self.assertIsNotNone(run_gate(cmd))

    def test_over_ssh_it_stays_gated(self):
        self.assertIsNotNone(run_gate("ssh nas 'd=$(mktemp -d); rm -rf $d'"))


if __name__ == "__main__":
    unittest.main()
