"""Evaluation harness: run the agent against chosen bug setups and score it.

Usage:
    python evaluate.py                                # clean API, B2, B6; 1 run each
    python evaluate.py --setups B2 --runs 3
    python evaluate.py --setups none,B2,B3+B5 --runs 3

A setup is a bug list: 'none' = clean API, 'B2' = one bug, 'B3+B5' = two bugs at once.
Every run gets a FRESH API server, so tasks from one run never leak into the next.
Results are saved to results.json after every run, so an interrupted evaluation keeps its data.
"""
import argparse
import json
import os
import subprocess
import sys
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)                      # main.py and bugs.json are looked up relative to here

import agent                        # noqa: E402  (after chdir)
from api_tools import BASE_URL, REPORTS, CALL_LOG   # noqa: E402
from score import score             # noqa: E402


def server_is_up():
    try:
        requests.get(BASE_URL + "/openapi.json", timeout=2)
        return True
    except Exception:
        return False


def start_server(bugs):
    env = {**os.environ, "BUGS": bugs}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--port", "8000"],
        env=env, cwd=HERE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):             # wait up to 30 seconds
        if server_is_up():
            return proc
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError("The API server did not start.")


def stop_server(proc):
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def summarize(results):
    lines = [
        "| Setup | Runs | Bugs found | False alarms | Gave up | Avg real calls | Avg endpoints covered | Avg minutes |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for setup in dict.fromkeys(r["setup"] for r in results):
        rs = [r for r in results if r["setup"] == setup]
        n = len(rs)
        possible = sum(len(r["active"]) for r in rs)
        found = sum(len(r["found"]) for r in rs)
        false_alarms = sum(len(r["false_alarms"]) for r in rs)
        found_txt = f"{found} of {possible}" if possible else "n/a (clean API)"
        gave_up = sum(1 for r in rs if r["ended"] != "summary")
        calls = sum(r["api_calls"] for r in rs) / n
        cov = sum(r["covered"] for r in rs) / n
        req = rs[0]["required"]
        mins = sum(r["seconds"] for r in rs) / n / 60
        lines.append(f"| {setup} | {n} | {found_txt} | {false_alarms} | {gave_up} | {calls:.1f} | "
                     f"{cov:.1f} of {req} | {mins:.1f} |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--setups", default="none,B2,B6")
    ap.add_argument("--runs", type=int, default=1)
    args = ap.parse_args()
    setups = [s.strip() for s in args.setups.split(",") if s.strip()]

    if server_is_up():
        sys.exit("An API server is already running on port 8000. "
                 "Stop it (Ctrl+C in its terminal) and run this again.")

    results = []
    total = len(setups) * args.runs
    done = 0
    for setup in setups:
        active = [] if setup.lower() == "none" else [b.strip() for b in setup.split("+")]
        for run in range(1, args.runs + 1):
            done += 1
            print(f"\n=== [{done}/{total}] setup {setup} | run {run}/{args.runs} ===")
            proc = start_server(",".join(active))
            t0 = time.time()
            try:
                stats = agent.run_agent(verbose=False)
                reports = list(REPORTS)
                call_log = list(CALL_LOG)
            finally:
                stop_server(proc)
            seconds = round(time.time() - t0)

            result = score(reports, active)
            results.append({"setup": setup, "run": run, "seconds": seconds,
                            **stats, **result, "reports": reports, "call_log": call_log})
            with open("results.json", "w", encoding="utf-8") as f:
                json.dump(results, f, indent=2)

            print(f"\n    found {result['found']}  missed {result['missed']}  "
                  f"false alarms {len(result['false_alarms'])}  duplicates {len(result['duplicates'])}  | "
                  f"calls {stats['api_calls']}, nudges {stats['nudges']}, "
                  f"coverage {stats['covered']}/{stats['required']}, "
                  f"ended: {stats['ended']}, {seconds}s")

    print("\n\nRESULTS (saved in results.json)\n")
    print(summarize(results))


if __name__ == "__main__":
    main()