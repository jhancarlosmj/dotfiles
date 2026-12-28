"""Compare GitHub Actions step times between two sets of job runs.

Usage: python3 -I ci_steps.py OWNER/REPO --before RUN[:ATTEMPT] ... --after RUN[:ATTEMPT] ...

Each RUN is a workflow run id; ATTEMPT defaults to 1. Takes the first job of each run
attempt, through `gh api`. Prints the median and range of every step that took a second
or more on either side, and of the whole job.
"""

import argparse
import json
import statistics
import subprocess
import sys
from datetime import datetime


def seconds(item):
    """Duration of a job or step from its started_at and completed_at."""
    parse = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
    return (parse(item["completed_at"]) - parse(item["started_at"])).total_seconds()


def fetch_job(repo, run, attempt):
    path = f"repos/{repo}/actions/runs/{run}/attempts/{attempt}/jobs"
    out = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True).stdout
    return json.loads(out)["jobs"][0]


def spread(values):
    return {"median": statistics.median(values), "min": min(values), "max": max(values), "n": len(values)}


def compare(before_jobs, after_jobs):
    """Rows of (step name, before spread or None, after spread or None), then the job total."""
    names = list(dict.fromkeys(s["name"] for job in before_jobs + after_jobs for s in job["steps"]))
    rows = []
    for name in names:
        sides = []
        for jobs in (before_jobs, after_jobs):
            values = [seconds(s) for job in jobs for s in job["steps"] if s["name"] == name]
            sides.append(spread(values) if values else None)
        if max((side["max"] for side in sides if side), default=0) >= 1:
            rows.append((name, *sides))
    rows.append(("TOTAL", spread([seconds(j) for j in before_jobs]), spread([seconds(j) for j in after_jobs])))
    return rows


def format_side(side):
    return f"{side['median']:4.0f} ({side['min']:.0f}-{side['max']:.0f})" if side else "   -        "


def parse_ref(ref):
    run, _, attempt = ref.partition(":")
    return run, attempt or "1"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo")
    parser.add_argument("--before", nargs="+", required=True)
    parser.add_argument("--after", nargs="+", required=True)
    args = parser.parse_args(argv)

    before = [fetch_job(args.repo, *parse_ref(r)) for r in args.before]
    after = [fetch_job(args.repo, *parse_ref(r)) for r in args.after]
    for job in before + after:
        if job.get("conclusion") != "success":
            print(f"warning: job {job.get('id')} concluded {job.get('conclusion')}", file=sys.stderr)
    print(f"{'step':48} {'before (n=' + str(len(before)) + ')':14} after (n={len(after)})")
    for name, b, a in compare(before, after):
        print(f"{name[:48]:48} {format_side(b):14} {format_side(a)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
