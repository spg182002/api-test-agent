"""Score the agent's bug reports against the answer key (bugs.json).

A report counts as FINDING a bug when:
  1. its endpoint matches the bug's endpoint, and
  2. its 'actual' text contains the bug's real status (bugs with 'actual_status' in bugs.json),
     or its 'expected'/'actual' text contains one of the bug's keywords (the other bugs).
A second report of a bug that was already found is a DUPLICATE, not a false alarm.
A report that matches no active bug is a FALSE ALARM.
Bugs that no report matched are MISSED.

Limitation: keyword matching is approximate. Read the first few runs by hand.
"""
import json
import re


def normalize_endpoint(text):
    """'get /tasks/12?x=1' -> 'GET /tasks/{id}' (same form as the answer key)."""
    method, _, path = str(text).strip().partition(" ")
    path = path.split("?")[0].rstrip("/") or "/"
    path = re.sub(r"/\d+(?=/|$)", "/{id}", path)
    path = re.sub(r"\{[^}]*\}", "{id}", path)
    return f"{method.upper()} {path}"


def _matches(bug, text, actual_text):
    """Bugs with an 'actual_status' are matched on the status the API really returned
    (what the agent got is the evidence, not what it expected). Others use keywords."""
    if bug.get("actual_status"):
        return str(bug["actual_status"]) in actual_text
    return any(k in text for k in bug["keywords"])


def score(reports, active_ids, answer_key_path="bugs.json"):
    key = {b["id"]: b for b in json.load(open(answer_key_path, encoding="utf-8"))}
    unmatched = [key[i] for i in active_ids if i in key]   # active bugs not yet found
    found, false_alarms, duplicates = [], [], []
    found_bugs = []

    for r in reports:
        endpoint = normalize_endpoint(r["endpoint"])
        text = (r["expected"] + " " + r["actual"]).lower()   # not the evidence: it quotes request bodies
        actual_text = r["actual"].lower()
        match = next((b for b in unmatched
                      if normalize_endpoint(b["endpoint"]) == endpoint
                      and _matches(b, text, actual_text)), None)
        if match:
            found.append(match["id"])
            found_bugs.append(match)
            unmatched.remove(match)
        elif any(normalize_endpoint(b["endpoint"]) == endpoint and _matches(b, text, actual_text)
                 for b in found_bugs):
            duplicates.append(r["endpoint"])   # a second report of a bug already found
        else:
            false_alarms.append(r["endpoint"])

    return {
        "active": list(active_ids),
        "found": found,
        "missed": [b["id"] for b in unmatched],
        "false_alarms": false_alarms,
        "duplicates": duplicates,
    }


def show(result):
    print(f"Bugs switched on : {result['active'] or 'none (clean API)'}")
    print(f"Found            : {result['found']}")
    print(f"Missed           : {result['missed']}")
    print(f"False alarms     : {result['false_alarms']}")
    if result.get("duplicates"):
        print(f"Duplicates       : {result['duplicates']}  (same bug reported again, not a false alarm)")


if __name__ == "__main__":
    # Demo with made-up reports, no agent or server needed.
    demo_reports = [
        {"endpoint": "GET /tasks/{task_id}", "expected": "404 for an unknown id",
         "actual": "200 with an empty body", "evidence": "GET /tasks/999 -> 200 {}"},
        {"endpoint": "PUT /tasks/{id}", "expected": "title present",
         "actual": "title missing", "evidence": "PUT with empty body -> 422"},
    ]
    print("Demo 1: B2 and B3 are on; the agent reports B2 plus one false alarm")
    show(score(demo_reports, ["B2", "B3"]))

    print("\nDemo 2: run 5 from the real agent (0 reports) with B2 on")
    show(score([], ["B2"]))

    print("\nDemo 3: clean API, agent reports something anyway")
    show(score(demo_reports[:1], []))