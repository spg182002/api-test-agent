import ast
import json
import re
import requests

BASE_URL = "http://127.0.0.1:8000"
ALLOWED_METHODS = {"GET", "POST", "PUT", "DELETE"}


# ---------- Tool 1: get_api_spec ----------

def describe(schema, spec):
    """Turn a JSON schema into a short text like 'integer, minimum=1, maximum=5'."""
    if "$ref" in schema:
        name = schema["$ref"].split("/")[-1]
        schema = spec["components"]["schemas"][name]
    if "anyOf" in schema:  # optional fields: pick the non-null option
        schema = next(s for s in schema["anyOf"] if s.get("type") != "null")
    parts = [schema.get("type", "")]
    for key in ("enum", "minimum", "maximum", "maxLength"):
        if key in schema:
            parts.append(f"{key}={schema[key]}")
    if "description" in schema:
        parts.append(f"note: {schema['description']}")
    return ", ".join(str(p) for p in parts)


def get_api_spec() -> str:
    """Fetch the OpenAPI spec and return a compact, readable summary."""
    try:
        spec = requests.get(f"{BASE_URL}/openapi.json", timeout=10).json()
    except Exception as e:
        return f"ERROR: could not read the API spec: {e}"

    lines = []
    for path, methods in spec["paths"].items():
        for method, info in methods.items():
            lines.append(f"{method.upper()} {path}  ({info.get('summary', '')})")
            for p in info.get("parameters", []):
                req = "required" if p.get("required") else "optional"
                lines.append(f"  {p['in']} param '{p['name']}' [{req}]: {describe(p['schema'], spec)}")
            body = info.get("requestBody")
            if body:
                ref = body["content"]["application/json"]["schema"]
                model = spec["components"]["schemas"][ref["$ref"].split("/")[-1]]
                required = model.get("required", [])
                for field, fschema in model["properties"].items():
                    req = "required" if field in required else "optional"
                    lines.append(f"  body field '{field}' [{req}]: {describe(fschema, spec)}")
            lines.append(f"  documented responses: {', '.join(info['responses'])}")
    return "\n".join(lines)


# ---------- Tool 2: call_api ----------

MAX_IDENTICAL_REQUESTS = 2   # the same request may be sent twice (e.g. before and after a delete)
_MISSING = set()   # requests that were sent once without expected_status
CALL_LOG = []   # every real request sent, so a run can be inspected afterwards


def call_api(method: str, path: str, body=None, api_key: str | None = None,
             expected_status=None) -> str:
    """Send one request. The caller must first say which status a CORRECT API returns
    (expected_status); the code compares it with the real status."""
    try:
        expected = int(expected_status)
    except (TypeError, ValueError):
        sent = (str(method).upper(), str(path), str(body), str(api_key))
        if sent not in _MISSING:
            _MISSING.add(sent)
            return (f"ERROR: expected_status is missing. Send the SAME request again and add it, "
                    f"for example: call_api(method=\"{str(method).upper()}\", path=\"{path}\", "
                    "expected_status=<the status code a correct API returns, like 200, 404 or 422>).")
        expected = None   # asked once already: send it anyway, but it cannot be compared
    method = str(method).upper()
    if method not in ALLOWED_METHODS:
        return f"ERROR: method must be one of {sorted(ALLOWED_METHODS)}, got '{method}'."
    if not str(path).startswith("/"):
        return "ERROR: path must start with '/', for example '/tasks/1'. Full URLs are not allowed."

    if isinstance(body, str):  # the model sometimes sends the body as a string
        try:
            body = json.loads(body)
        except json.JSONDecodeError:
            try:
                body = ast.literal_eval(body)  # also accept Python style: {'title': 'x'}
            except (ValueError, SyntaxError):
                body = None
            if not isinstance(body, dict):
                return "ERROR: body must be a JSON object, for example {\"title\": \"x\"}."

    same = [c for c in CALL_LOG if c["request"] == f"{method} {path}"
            and c["body"] == body and c["api_key"] == api_key]
    if len(same) >= MAX_IDENTICAL_REQUESTS:
        return (f"ERROR: you already sent this exact request {len(same)} times. Do not repeat it. "
                "Test something different: another endpoint, another id, or another kind of invalid input.")

    headers = {"x-api-key": api_key} if api_key else {}
    try:
        r = requests.request(method, BASE_URL + path, json=body, headers=headers, timeout=10)
    except Exception as e:
        return f"ERROR: request failed: {e}"

    text = r.text[:1000] if r.text else "(empty body)"
    reported = any(_norm(rp["endpoint"]) == _norm(f"{method} {path}") for rp in REPORTS)
    seen_before = expected is not None and reported and any(
        c["request"] == f"{method} {path}" and c["expected"] == expected
        and c["status"] == r.status_code for c in CALL_LOG)
    if expected is None:
        check = (f"CHECK: NOT CHECKED - you gave no expected_status. Decide yourself whether "
                 f"STATUS {r.status_code} is what a correct API returns; if not, call report_bug. "
                 "Next time pass expected_status.")
    elif r.status_code == expected:
        check = f"CHECK: OK (you expected {expected})"
    elif seen_before:
        check = (f"CHECK: REPEAT MISMATCH - the same mismatch as before (expected {expected}, "
                 f"got {r.status_code}). It is already handled: do NOT report it again and do not "
                 "repeat this request. Test something different.")
    else:
        check = (f"CHECK: MISMATCH - you expected {expected} but the API returned {r.status_code}. "
                 "Decide who is wrong: re-read the rules. If your expectation was wrong (for example "
                 "you forgot that a task was deleted), do NOT report it; continue testing. "
                 f"If a correct API would really return {expected}, call report_bug now, "
                 "before sending any other request.")
    CALL_LOG.append({"request": f"{method} {path}", "body": body, "api_key": api_key,
                     "expected": expected, "status": r.status_code, "response": text[:200]})
    return f"STATUS {r.status_code}\nBODY: {text}\n{check}"


# ---------- Tool 3: report_bug ----------

REPORTS = []


def reset_reports():
    REPORTS.clear()
    CALL_LOG.clear()
    _MISSING.clear()


def _norm(endpoint):
    """'get /tasks/12?x=1' or 'GET /tasks/{task_id}' -> 'GET /tasks/{id}'."""
    method, _, path = str(endpoint).strip().partition(" ")
    path = path.split("?")[0].rstrip("/") or "/"
    path = re.sub(r"/\d+(?=/|$)", "/{id}", path)
    path = re.sub(r"\{[^}]*\}", "{id}", path)
    return f"{method.upper()} {path}"


def report_bug(endpoint: str, expected: str, actual: str, evidence: str) -> str:
    """Record one suspected bug. Rejects incomplete or duplicate reports."""
    fields = {"endpoint": endpoint, "expected": expected,
              "actual": actual, "evidence": evidence}
    for name, value in fields.items():
        if not value or not str(value).strip():
            return f"ERROR: '{name}' is required and must not be empty."

    if str(endpoint).strip().startswith("/"):
        path_norm = _norm("GET " + str(endpoint).strip()).split(" ", 1)[1]
        methods = {c["request"].split(" ", 1)[0] for c in CALL_LOG
                   if _norm(c["request"]).split(" ", 1)[1] == path_norm
                   and (c["expected"] is None or c["status"] != c["expected"])}
        if len(methods) == 1:
            endpoint = f"{methods.pop()} {str(endpoint).strip()}"
            fields["endpoint"] = endpoint

    parts = str(endpoint).split(" ", 1)
    if len(parts) != 2 or parts[0].upper() not in ALLOWED_METHODS or not parts[1].startswith("/"):
        return "ERROR: endpoint must look like 'GET /tasks/{id}' (method, space, path)."

    # A report must be backed by a real mismatch in the request log
    wanted = _norm(endpoint)
    backing = [c for c in CALL_LOG
               if _norm(c["request"]) == wanted
               and (c["expected"] is None or c["status"] != c["expected"])]
    if not backing:
        return (f"ERROR: no request to {wanted} had a CHECK: MISMATCH, so there is nothing to report. "
                "A bug report must be backed by a real request whose status differed from your expectation.")
    if not any(str(c["status"]) in str(actual) for c in backing):
        seen = sorted({c["status"] for c in backing})
        return (f"ERROR: 'actual' must state the status the API really returned for {wanted}. "
                f"The mismatched responses had status {seen}.")

    key = (str(endpoint).strip().upper(), str(expected).strip().lower(), str(actual).strip().lower())
    if any((r["endpoint"].upper(), r["expected"].lower(), r["actual"].lower()) == key for r in REPORTS):
        return ("ERROR: this bug is already reported. Do not report it again and do not repeat the "
                "test that found it. Move on: test another endpoint or another kind of input.")

    REPORTS.append({k: str(v).strip() for k, v in fields.items()})
    return f"OK: bug #{len(REPORTS)} recorded."


# ---------- Quick manual test of report_bug (needs no server) ----------

if __name__ == "__main__":
    CALL_LOG.append({"request": "GET /tasks/999", "body": None, "api_key": None,
                     "expected": 404, "status": 200, "response": "{}"})
    print(report_bug("GET /tasks/{id}", "404 for unknown id", "200 with empty body",
                     "GET /tasks/999 returned STATUS 200 BODY: {}"))
    print(report_bug("GET /tasks/{id}", "404 for unknown id", "200 again", "same"))  # duplicate
    print(report_bug("", "x", "y", "z"))                                            # empty field
    print(report_bug("tasks", "x", "y", "z"))                                       # bad endpoint format
    print(REPORTS)