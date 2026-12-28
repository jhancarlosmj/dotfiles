"""Time each old command against its Bun replacement.

Usage: python3 -I bench.py CASES.json [--runs N] [--out RESULTS.json]

CASES.json is a list of {"name", "cwd", "before", "after"}. "cwd" is relative to the
directory that holds CASES.json, or absolute. Each command runs once to warm up, then
N times (default 10). The table gives the median, and the exit codes seen, which must
match between the two commands for the times to mean anything.
"""

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path


def time_command(command, cwd, runs):
    """Runs the command once to warm up, then `runs` times. Returns (seconds, exit codes)."""
    subprocess.run(command, shell=True, cwd=cwd, capture_output=True)
    seconds, codes = [], set()
    for _ in range(runs):
        start = time.perf_counter()
        result = subprocess.run(command, shell=True, cwd=cwd, capture_output=True)
        seconds.append(time.perf_counter() - start)
        codes.add(result.returncode)
    return seconds, sorted(codes)


def summarise(name, before, after):
    """One row: medians, ranges, speed-up and exit codes for one case."""
    (before_s, before_codes), (after_s, after_codes) = before, after
    before_median, after_median = statistics.median(before_s), statistics.median(after_s)
    return {
        "name": name,
        "before": {"median": before_median, "min": min(before_s), "max": max(before_s), "codes": before_codes},
        "after": {"median": after_median, "min": min(after_s), "max": max(after_s), "codes": after_codes},
        "speedup": before_median / after_median if after_median else None,
        "same_codes": before_codes == after_codes,
    }


def format_row(row):
    flag = "" if row["same_codes"] else "  EXIT CODES DIFFER"
    speedup = f"x{row['speedup']:.1f}" if row["speedup"] else "-"
    return (
        f"{row['name']:24} before {row['before']['median']:7.2f} s  "
        f"after {row['after']['median']:7.2f} s  {speedup:>7}  "
        f"exits {row['before']['codes']}/{row['after']['codes']}{flag}"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("cases", type=Path)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    base = args.cases.resolve().parent
    rows = []
    for case in json.loads(args.cases.read_text()):
        cwd = (base / case["cwd"]).resolve()
        before = time_command(case["before"], cwd, args.runs)
        after = time_command(case["after"], cwd, args.runs)
        row = summarise(case["name"], before, after)
        rows.append(row)
        print(format_row(row), flush=True)
    if args.out:
        args.out.write_text(json.dumps(rows, indent=1))
    return 0 if all(row["same_codes"] for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
