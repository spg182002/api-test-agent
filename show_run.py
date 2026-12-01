import json
r = json.load(open("results.json"))[-1]
print("ended:", r["ended"], "| steps:", r["steps"], "| real calls:", r["api_calls"],
      "| max prompt tokens:", r["max_prompt_tokens"], "(limit 8192)")
print("\nREJECTED TOOL CALLS:", len(r["tool_errors"]))
for e in r["tool_errors"]:
    print(f"  step {e['step']} {e['tool']}: {e['args']}\n     -> {e['error']}")
print("\nREQUESTS SENT:")
for c in r["call_log"]:
    print(" ", c["request"], "| expected", c["expected"], "| got", c["status"])
print("\nREPORTS:", len(r["reports"]))
for x in r["reports"]:
    print(" ", x["endpoint"], "| expected", x["expected"], "| actual", x["actual"])