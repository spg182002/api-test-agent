import inspect
import ast
import json
import re
import time

import ollama

from api_tools import get_api_spec, call_api, report_bug, reset_reports, REPORTS

MODEL = "llama3.1:8b"
MAX_STEPS = 40
MIN_API_CALLS = 12  # a final summary is not accepted before this many real call_api calls
STUCK_AFTER = 3      # rejected tool calls in a row before the loop steps in
MAX_UNSTICK = 8      # how many times it may step in per run
MAX_NUDGES = 15     # how many times the loop pushes the model back to using tools

# Limits on everything the agent waits for or produces
client = ollama.Client(timeout=180)          # a stuck model call fails after 3 minutes
MODEL_OPTIONS = {
    "temperature": 0.2,      # small randomness: temperature 0 caused a repeat loop (finding A-011)
    "repeat_penalty": 1.1,   # discourages the model from repeating itself
    "num_ctx": 8192,         # bigger context window so the prompt is not cut off
    "num_predict": 600,      # cap one answer so it cannot ramble forever
}

SYSTEM_PROMPT = """You are an API tester. Test the Task Manager API and find bugs.

Process:
1. Call get_api_spec first.
2. Create test data before testing it: use POST /tasks to create a task, and note its id.
3. For each endpoint, test the normal case, then invalid input and unknown ids.
4. After any change (create, update, delete), verify it with a follow-up GET.
5. Compare every response with what a CORRECT REST API returns, then decide.

What a correct REST API returns:
- Create: 201. Valid reads and updates: 200. Delete: 204.
- Unknown id: 404 (never 200).
- Invalid input (empty title, out-of-range values, wrong types): 422.
- Missing or invalid API key: 401. Valid key without permission: 403.
- Response fields match the documented types (a number is not a string).
- A deleted item cannot be fetched afterwards.

Test checklist (send each of these as a real call_api request):
- every endpoint: one valid request, one request with an id that does not exist (use 99999), and one invalid input where the endpoint takes a body or parameters
- /admin/stats: once with no key, once with 'user-key', once with 'admin-key'

GET and DELETE requests have no body: never send one. Invalid input (422) only applies to the body of POST and PUT.

Before EVERY call_api request, work out the status code a correct REST API returns for it and pass it as expected_status. Think about the state first: a task you deleted no longer exists (so GET, PUT and DELETE on it return 404); a valid body sent to an existing id succeeds (PUT returns 200, POST returns 201); an invalid body returns 422.

API requirements:
- /admin/stats is for admins only: 'admin-key' returns 200, 'user-key' returns 403, no key returns 401.

The tool compares your expected_status with the real status. If the result says CHECK: MISMATCH, decide who is wrong before reporting: re-read the rules above. If your expectation was wrong, do NOT report a bug; just continue testing. Only call report_bug when a correct API would really have returned your expected status.

Findings only count if you call the report_bug tool. Bugs mentioned only in your final text are ignored.

Reporting rules:
- Only call report_bug when a response differs from the list above.
- A correct error (404 for an unknown id, 422 for invalid input) is NOT a bug.
- Evidence must quote the real request and response you saw.
- Valid API keys are 'user-key' and 'admin-key'. Do not invent keys.

Important:
- You can only learn how the API behaves by calling call_api. NEVER write requests or responses yourself: any response you did not get from call_api is invented.
- Call one tool at a time and wait for its result.
- Reply with a final summary only after you have made real call_api calls for every endpoint."""

TOOL_FUNCTIONS = {"get_api_spec": get_api_spec, "call_api": call_api, "report_bug": report_bug}

TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "get_api_spec",
        "description": "Get a summary of the API's endpoints, parameters and field limits.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "call_api",
        "description": "Send one HTTP request to the API and get the status code and response body.",
        "parameters": {"type": "object", "properties": {
            "method": {"type": "string", "description": "GET, POST, PUT or DELETE"},
            "path": {"type": "string", "description": "Path starting with '/', e.g. '/tasks/1' or '/tasks?page=2&limit=5'"},
            "body": {"type": "object", "description": "JSON body for POST/PUT, e.g. {\"title\": \"x\", \"priority\": 2}"},
            "api_key": {"type": "string", "description": "Optional API key sent as the x-api-key header"},
            "expected_status": {"type": "integer", "description": "The HTTP status code a CORRECT API returns for this request, e.g. 404 for an unknown id. Decide it BEFORE sending."}},
            "required": ["method", "path", "expected_status"]}}},
    {"type": "function", "function": {
        "name": "report_bug",
        "description": "Report one bug you have confirmed, with evidence from a real response.",
        "parameters": {"type": "object", "properties": {
            "endpoint": {"type": "string", "description": "Method and path, e.g. 'GET /tasks/{id}'"},
            "expected": {"type": "string", "description": "What a correct API would return"},
            "actual": {"type": "string", "description": "What the API really returned"},
            "evidence": {"type": "string", "description": "The request you sent and the response you got"}},
            "required": ["endpoint", "expected", "actual", "evidence"]}}},
]


ARG_ALIASES = {"call_api": {"data": "body", "json": "body", "payload": "body", "url": "path"}}


def _as_dict(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        for parse in (json.loads, ast.literal_eval):
            try:
                out = parse(value)
                if isinstance(out, dict):
                    return out
            except Exception:
                pass
    return None


def _report_from_message(args):
    """The model often files a bug as one sentence ('Expected 404 but got 200 for GET /tasks/1').
    If that sentence holds endpoint, expected and actual, turn it into the proper fields."""
    for key in ("message", "bug_message", "description", "text", "bug"):
        if key in args and "endpoint" not in args:
            msg = str(args[key])
            ep = re.search(r"\b(GET|POST|PUT|DELETE)\s+(/[^\s,;:]*[^\s,;:.])", msg)
            exp = re.search(r"(?:expected|should (?:return|be))[^0-9]{0,40}(\d{3})", msg, re.I)
            act = re.search(r"(?:got|returned|actual)[^0-9]{0,40}(\d{3})", msg, re.I)
            if ep and exp and act:
                args.pop(key)
                args["endpoint"] = f"{ep.group(1)} {ep.group(2)}"
                args.setdefault("expected", exp.group(1))
                args.setdefault("actual", act.group(1))
                args.setdefault("evidence", msg)
            return


def run_tool(name, args):
    """Run one tool safely: never crash the loop, return errors as text."""
    for wrong, right in ARG_ALIASES.get(name, {}).items():   # be forgiving about argument names
        if wrong in args and right not in args:
            args[right] = args.pop(wrong)
    if name == "report_bug":
        _report_from_message(args)
    if name == "call_api":
        body = _as_dict(args.get("body"))
        if body is not None:                      # key sent inside the body -> move it to api_key
            moved = False
            for k in list(body):
                if str(k).lower() in ("x-api-key", "api_key", "api-key") and "api_key" not in args:
                    args["api_key"] = body.pop(k)
                    moved = True
            if moved:
                args["body"] = body or None
        hdrs = args.pop("headers", None)
        if isinstance(hdrs, dict) and "api_key" not in args:
            for k, v in hdrs.items():
                if str(k).lower() == "x-api-key" and v:
                    args["api_key"] = v
        for q in ("params", "query_string", "query"):
            if q in args:
                val = args.pop(q)
                if isinstance(val, dict):
                    val = "&".join(f"{k}={v}" for k, v in val.items())
                val = str(val or "").lstrip("?&")
                if val and "path" in args:
                    sep = "&" if "?" in str(args["path"]) else "?"
                    args["path"] = f"{args['path']}{sep}{val}"
    fn = TOOL_FUNCTIONS.get(name)
    if fn is None:
        return f"ERROR: unknown tool '{name}'. Available: {list(TOOL_FUNCTIONS)}"
    allowed = list(inspect.signature(fn).parameters)
    bad = [k for k in args if k not in allowed]
    if bad:
        return f"ERROR: {name} does not accept {bad}. It only accepts: {allowed}."
    try:
        return fn(**args)
    except Exception as e:
        return f"ERROR calling {name}: {e}"


def extract_text_tool_call(text):
    """llama3.1 sometimes writes a tool call as JSON text instead of a real tool call.
    Find it and return (name, arguments), or None."""
    if not text:
        return None
    start = text.find('{"name"')
    if start == -1:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return None
    params = obj.get("parameters", obj.get("arguments", {})) if isinstance(obj, dict) else None
    if isinstance(obj, dict) and isinstance(obj.get("name"), str) and isinstance(params, dict):
        return obj["name"], params
    return None


def normalize(method, path):
    """'get', '/tasks/12?x=1' -> 'GET /tasks/{id}'. Same form for spec paths and real calls."""
    path = str(path).split("?")[0].rstrip("/") or "/"
    path = re.sub(r"/\d+(?=/|$)", "/{id}", path)
    path = re.sub(r"\{[^}]*\}", "{id}", path)
    return str(method).upper() + " " + path


def spec_endpoints(spec_text):
    """Endpoints listed in the spec summary returned by get_api_spec."""
    found = set()
    for m in re.finditer(r"^(GET|POST|PUT|DELETE) (\S+)", spec_text, re.M):
        found.add(normalize(m.group(1), m.group(2)))
    return found


def run_agent(verbose=True):
    """Run one testing session. Returns statistics; the bug reports are in api_tools.REPORTS."""
    def say(*a, **k):
        if verbose:
            print(*a, **k)

    reset_reports()
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "Test the API now."},
    ]
    api_calls = 0
    nudges = 0
    pending = []          # MISMATCH results the agent has not reported yet
    tool_errors = []      # every rejected tool call, for diagnosis
    max_prompt_tokens = 0 # largest prompt the model received (num_ctx is 8192)
    nudge_replies = []
    consecutive_errors = 0   # rejected tool calls in a row
    unstick = 0              # how often the loop stepped in
    text_calls = 0
    required, covered = set(), set()   # endpoints in the spec / endpoints actually exercised
    ended = "max_steps"                # how the run ended: summary, max_steps or model_error
    steps_used = 0
    for step in range(1, MAX_STEPS + 1):
        steps_used = step
        say(f"[step {step}] asking the model...", flush=True)
        t0 = time.time()
        resp = None
        for attempt in (1, 2):
            try:
                resp = client.chat(model=MODEL, messages=messages, tools=TOOL_SCHEMAS,
                                   options=MODEL_OPTIONS)
                break
            except Exception as e:
                print(f"\n[step {step}] model call failed (attempt {attempt}): {e}", flush=True)
        if resp is None:
            print(f"\nSTOPPED: the model call failed twice at step {step}")
            ended = "model_error"
            break
        say(f"[step {step}] model answered in {time.time() - t0:.0f}s", flush=True)
        if not verbose:
            print(".", end="", flush=True)   # progress dot
        max_prompt_tokens = max(max_prompt_tokens, getattr(resp, "prompt_eval_count", None) or 0)
        messages.append(resp.message)

        # Collect tool calls: the proper way, or a call written as text
        calls = [(c.function.name, dict(c.function.arguments)) for c in (resp.message.tool_calls or [])]
        if not calls:
            parsed = extract_text_tool_call(resp.message.content)
            if parsed:
                calls = [parsed]
                text_calls += 1
                say(f"[step {step}] (tool call was written as text; running it anyway)", flush=True)

        if not calls:
            # Guardrail: no final answer before enough REAL testing, covering every endpoint
            missing = required - covered
            if (api_calls < MIN_API_CALLS or missing or pending) and nudges < MAX_NUDGES:
                nudges += 1
                todo = f" Endpoints not tested yet: {sorted(missing)}." if missing else ""
                if pending:
                    todo += (f" These requests returned CHECK: MISMATCH and are not reported yet: "
                             f"{pending}. Call report_bug for each one whose expectation was right.")
                    pending.clear()   # remind once, so this cannot loop forever
                say(f"[step {step}] NUDGE {nudges}: {api_calls} real calls, "
                    f"{len(missing)} endpoints untested", flush=True)
                messages.append({"role": "user", "content": (
                    f"You have made {api_calls} real requests.{todo} Do not describe or invent "
                    "tests. Call the call_api tool now to send the next real request "
                    "(a valid case first, then an unknown id or invalid input).")})
                continue
            say(f"\n[step {step}] FINAL SUMMARY: {resp.message.content}")
            ended = "gave_up" if (api_calls < MIN_API_CALLS or missing) else "summary"
            break

        for name, args in calls:
            result = run_tool(name, args)
            consecutive_errors = consecutive_errors + 1 if result.startswith("ERROR") else 0
            if result.startswith("ERROR"):
                tool_errors.append({"step": step, "tool": name, "args": str(args)[:150], "error": result[:160]})
            if name == "call_api" and not result.startswith("ERROR"):
                api_calls += 1   # failed calls (bad arguments) are not real requests
            if name == "get_api_spec":
                required |= spec_endpoints(result)
            if name == "call_api" and not result.startswith("ERROR"):
                covered.add(normalize(args.get("method", ""), args.get("path", "")))
            if name == "call_api" and "CHECK: MISMATCH" in result:
                pending.append(f"{str(args.get('method', '')).upper()} {args.get('path', '')}")
            if name == "report_bug" and result.startswith("OK") and pending:
                pending.pop(0)
            say(f"[step {step}] {name}({args})\n    -> {result[:300]}", flush=True)
            messages.append({"role": "tool", "tool_name": name, "content": result})

        if consecutive_errors >= STUCK_AFTER and unstick < MAX_UNSTICK:
            unstick += 1
            consecutive_errors = 0
            left = sorted(required - covered)
            if left:
                advice = (f"Next, test this endpoint: {left[0]}. Send ONE call_api with method, path "
                          "and expected_status (the status code a correct API returns).")
            else:
                advice = "Report any confirmed bugs with report_bug, then give your final summary."
            say(f"[step {step}] STUCK ({unstick}): several rejected calls in a row, redirecting", flush=True)
            messages.append({"role": "user", "content":
                             "Your last tool calls were rejected, and repeating them will not help. " + advice})
    else:
        say("\nSTOPPED: hit MAX_STEPS without a final summary")

    missing = required - covered
    say(f"\nREAL call_api CALLS: {api_calls}   NUDGES: {nudges}   TEXT-FORM TOOL CALLS: {text_calls}")
    say(f"ENDPOINT COVERAGE: {len(required & covered)} of {len(required)}"
        + (f"   not tested: {sorted(missing)}" if missing else ""))
    say(f"BUG REPORTS ({len(REPORTS)}):")
    for r in REPORTS:
        say(f"  - {r['endpoint']}: expected {r['expected']} / got {r['actual']}")

    return {"api_calls": api_calls, "nudges": nudges, "text_calls": text_calls,
            "covered": len(required & covered), "required": len(required),
            "steps": steps_used, "ended": ended, "nudge_replies": nudge_replies,
            "tool_errors": tool_errors, "max_prompt_tokens": max_prompt_tokens,
            "unstick": unstick}


if __name__ == "__main__":
    run_agent()