"""Tests for bench.py and ci_steps.py. They need no network and no Bun.

Run: python3 -I -m unittest discover -s claude/skills/bun-toolchain/tests
"""

import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bench = load("bench")
ci_steps = load("ci_steps")


BASE = datetime(2026, 12, 28, 10, 0, 0)


def at(offset):
    """An ISO timestamp `offset` seconds after BASE, as GitHub writes them."""
    return (BASE + timedelta(seconds=offset)).strftime("%Y-%m-%dT%H:%M:%SZ")


def step(name, start, end):
    return {"name": name, "started_at": at(start), "completed_at": at(end)}


def job(steps, start, end):
    return {"started_at": at(start), "completed_at": at(end), "steps": steps}


class SummariseTest(unittest.TestCase):
    def test_medians_and_speedup(self):
        row = bench.summarise("tests", ([1.0, 2.0, 3.0], [0]), ([0.5, 0.5, 1.0], [0]))
        self.assertEqual(row["before"]["median"], 2.0)
        self.assertEqual(row["after"]["median"], 0.5)
        self.assertEqual(row["speedup"], 4.0)
        self.assertTrue(row["same_codes"])

    def test_flags_different_exit_codes(self):
        row = bench.summarise("format", ([1.0], [1]), ([0.1], [0]))
        self.assertFalse(row["same_codes"])
        self.assertIn("EXIT CODES DIFFER", bench.format_row(row))


class BenchMainTest(unittest.TestCase):
    def test_runs_cases_relative_to_the_cases_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "pkg").mkdir()
            Path(tmp, "pkg", "marker").write_text("")
            check = f"{sys.executable} -c \"import os,sys; sys.exit(0 if os.path.exists('marker') else 3)\""
            cases = [{"name": "cwd", "cwd": "pkg", "before": check, "after": check}]
            Path(tmp, "cases.json").write_text(json.dumps(cases))
            out = Path(tmp, "results.json")
            code = bench.main([str(Path(tmp, "cases.json")), "--runs", "2", "--out", str(out)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.read_text())[0]["before"]["codes"], [0])

    def test_fails_when_exit_codes_differ(self):
        with tempfile.TemporaryDirectory() as tmp:
            cases = [{"name": "differ", "cwd": ".", "before": "exit 0", "after": "exit 1"}]
            Path(tmp, "cases.json").write_text(json.dumps(cases))
            self.assertEqual(bench.main([str(Path(tmp, "cases.json")), "--runs", "1"]), 1)


class CompareTest(unittest.TestCase):
    def test_step_medians_and_total(self):
        before = [job([step("Initialize containers", 0, 15), step("Run pnpm test", 15, 25)], 0, 60)]
        after = [
            job([step("Run pnpm test", 0, 10), step("Start PostgreSQL", 10, 10)], 0, 49),
            job([step("Run pnpm test", 0, 12)], 0, 51),
        ]
        rows = {name: (b, a) for name, b, a in ci_steps.compare(before, after)}
        self.assertEqual(rows["Initialize containers"][0]["median"], 15)
        self.assertIsNone(rows["Initialize containers"][1])
        self.assertEqual(rows["Run pnpm test"][1]["median"], 11)
        self.assertNotIn("Start PostgreSQL", rows)
        self.assertEqual(rows["TOTAL"][0]["median"], 60)
        self.assertEqual(rows["TOTAL"][1]["median"], 50)

    def test_parse_ref_defaults_to_the_first_attempt(self):
        self.assertEqual(ci_steps.parse_ref("123"), ("123", "1"))
        self.assertEqual(ci_steps.parse_ref("123:4"), ("123", "4"))


if __name__ == "__main__":
    unittest.main()
