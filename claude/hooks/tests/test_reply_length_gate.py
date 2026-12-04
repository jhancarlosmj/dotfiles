"""Tests for reply-length-gate.sh: a short message gets a short reply.

Run: python3 -I -m unittest discover -s claude/hooks/tests
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parent.parent / "reply-length-gate.sh"
LONG_REPLY = " ".join(["palabra"] * 150)


def said_turn(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def replied_turn(text):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": text}]}}


def tool_call():
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]}}


def tool_result():
    return {"type": "user", "toolUseResult": {"stdout": ""}, "message": {
        "role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": ""}]}}


NOTIFICATION = "<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n</task-notification>"


def run_gate(said, replied, before=()):
    """Return the block reason, or None when the reply goes out."""
    return run_gate_on([*before, said_turn(said), replied_turn(replied)])


def run_gate_on(records):
    with tempfile.TemporaryDirectory() as tmp:
        transcript = Path(tmp) / "t.jsonl"
        transcript.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
        payload = {"transcript_path": str(transcript)}
        out = subprocess.run(["bash", str(GATE)], input=json.dumps(payload),
                             capture_output=True, text=True, timeout=20).stdout
    return json.loads(out)["reason"] if out.strip() else None


class ReplyLengthGate(unittest.TestCase):
    def test_long_reply_to_short_message_is_bounced(self):
        self.assertIsNotNone(run_gate("¿ese hook es necesario?", LONG_REPLY))

    def test_short_reply_goes_out(self):
        self.assertIsNone(run_gate("¿ese hook es necesario?", "Sí."))

    def test_asking_for_information_allows_length(self):
        # "dame más información" asked for detail and was bounced (1 Nov).
        self.assertIsNone(run_gate("dame más información sobre el panel de Arsys", LONG_REPLY))

    def test_information_without_accent_allows_length(self):
        self.assertIsNone(run_gate("dame mas informacion sobre el panel", LONG_REPLY))

    def test_castilian_explain_allows_length(self):
        self.assertIsNone(run_gate("explícame por qué falla", LONG_REPLY))

    def test_long_message_allows_long_reply(self):
        self.assertIsNone(run_gate(" ".join(["palabra"] * 40), LONG_REPLY))

    def test_reply_to_a_bang_command_is_measured_alone(self):
        # Jhan Carlos ran "! gh api ..." after a long turn answering "push": the
        # 31-word reply to its output was counted with that turn's prose (2 Nov).
        bang = "<bash-input> gh api repos/x/y</bash-input>"
        long_turn = [said_turn("push"), replied_turn(LONG_REPLY)]
        self.assertIsNone(run_gate(bang, "Aplicado.", before=long_turn))

    def test_narration_before_a_tool_call_is_not_the_reply(self):
        # "Continua" started 87 tool calls, and the lines said between them
        # were counted as the reply: 308 words for a short answer (3 Dec).
        work = [said_turn("continua")]
        for _ in range(10):
            work += [replied_turn(" ".join(["paso"] * 20)), tool_call(), tool_result()]
        self.assertIsNone(run_gate_on([*work, replied_turn("Hecho.")]))

    def test_long_reply_after_a_tool_call_is_bounced(self):
        work = [said_turn("continua"), replied_turn("Miro."), tool_call(), tool_result()]
        self.assertIsNotNone(run_gate_on([*work, replied_turn(LONG_REPLY)]))

    def test_reply_to_a_task_notification_answers_no_message(self):
        # A reviewer ended hours after a 6-word message, and the report on it
        # was bounced as the reply to that message (3 Dec).
        records = [said_turn("lanza los agentes"), replied_turn("Lanzados."),
                   said_turn(NOTIFICATION), replied_turn(LONG_REPLY)]
        self.assertIsNone(run_gate_on(records))

    def test_reply_to_a_queued_task_notification_answers_no_message(self):
        queued = {"type": "attachment", "attachment": {
            "type": "queued_command", "prompt": NOTIFICATION,
            "origin": {"kind": "task-notification"}}}
        records = [said_turn("lanza los agentes"), replied_turn("Lanzados."),
                   queued, replied_turn(LONG_REPLY)]
        self.assertIsNone(run_gate_on(records))

    def test_message_after_a_task_notification_is_measured(self):
        records = [said_turn("lanza los agentes"), said_turn(NOTIFICATION),
                   replied_turn("Anotado."), said_turn("¿y ahora?"),
                   replied_turn(LONG_REPLY)]
        self.assertIsNotNone(run_gate_on(records))


if __name__ == "__main__":
    unittest.main()
