"""Re-score saved results with the current score.py and bugs.json, without re-running the agent.

Usage:  python rescore.py results_v2.json
"""
import json
import sys

from score import score
from evaluate import summarize

path = sys.argv[1] if len(sys.argv) > 1 else "results.json"
runs = json.load(open(path, encoding="utf-8"))
for r in runs:
    r.update(score(r["reports"], r["active"]))
print(f"Re-scored {len(runs)} runs from {path}\n")
print(summarize(runs))