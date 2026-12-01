# API Testing Agent

An LLM agent that tests a REST API on its own, finds bugs, and reports them. It is **evaluated against deliberately injected bugs**: every run is scored for bugs found, bugs missed and false alarms, and runs are repeated because the agent is non-deterministic.

> **Status: evaluation complete (three rounds, 27 runs).** The agent, guardrails and evaluation harness work. The results are modest and honestly reported below: with a local 8B model the agent finds bugs that break a rule stated in its prompt, but it produces many false alarms. Results are from small samples (3 runs per setup) and are indicative, not precise.

Built from scratch in Python with **no agent framework**, using a local model (`llama3.1:8b` through Ollama), so every part of the agent loop is visible.

## Why this project

I am an SDET. I previously built a local RAG chatbot (Ollama, Chroma, pytest, DeepEval) and tested it by injecting bugs and tracing each one to the pipeline layer that caused it. This project is the second step:

1. **Build an agent** that acts as the tester: it reads an API spec, decides which requests to send, judges the responses and files bug reports.
2. **Test the agent itself** the way I tested the RAG app: known defects as ground truth, repeated runs, and measured rates instead of one lucky demo.

Most agent demos show one successful run. The point here is to measure how often the agent is right, and to record why it fails when it does (see the [findings log](#findings-log)).

## Results

Final configuration (v3): `llama3.1:8b`, 3 runs per setup, one laptop, about 1 hour 50 minutes in total. Raw data: `results_v3.json`.

| Setup | Runs | Bugs found | False alarms | Gave up | Avg real calls | Avg endpoints covered | Avg minutes |
|---|---|---|---|---|---|---|---|
| none (clean API) | 3 | n/a | 5 | 1 | 14.3 | 6.0 of 6 | 12.8 |
| B2 | 3 | 3 of 3 | 7 | 1 | 18.0 | 5.3 of 6 | 11.3 |
| B6 | 3 | 2 of 3 (see below) | 13 | 3 | 14.0 | 5.3 of 6 | 13.2 |

How to read it: on the clean API every report is a false alarm. "Gave up" counts runs that did not end with a normal summary (step limit reached, or too few requests or too little coverage).

### Three rounds on the same 9-run evaluation

All three files were re-scored with the current scorer (`rescore.py`), so they are comparable.

| Round | B2 found | B6 found | False alarms (none / B2 / B6) | Gave up | Avg minutes |
|---|---|---|---|---|---|
| v1 baseline | 2 of 3 | 0 of 3 | 4 / 1 / 4 | 8 of 9 | 10 to 13 |
| v2 (deadlock fixed) | 3 of 3 | 1 of 3 | 7 / 6 / 15 | 1 of 9 | 6 to 7 |
| v3 (final) | 3 of 3 | 2 of 3 | 5 / 7 / 13 | 5 of 9 | 11 to 13 |

- **v1 to v2 is a real improvement.** In v1, 4 of 9 runs sent zero real requests: a required `expected_status` argument deadlocked the model (A-030). Fixing that made every run cover all endpoints.
- **v2 to v3 is not a clear improvement.** One more B6 find, but more runs hit the step limit and runs were about twice as slow. With 3 runs per setup, these differences are within noise.

### What the numbers do and do not show

I read the v3 reports against the request logs by hand:

- **B2, 3 of 3, is genuine.** In each run the agent sent a request for an unknown or deleted id, got `200` with `{}` where a correct API returns `404`, and reported it.
- **B6, 2 of 3, is really one clean find.** Run 3 sent `user-key`, expected 403, got 200 and reported it. Run 2 was credited although the agent expected 401 (a valid user key should give 403): right symptom, wrong reasoning (A-035). Run 1 never sent `user-key`, so it could not find the bug.
- **Every false alarm on the clean API was a wrong prediction by the agent.** The API answered correctly each time; the agent expected, for example, `200` for `/admin/stats` with no key, or `422` for an unknown id (A-034).
- **The prompt states the correct behaviour that B2 and B6 violate** (for example "unknown id: 404, never 200" and the admin-key rules). The results therefore measure whether the agent notices a violation of a stated rule, not whether it discovers bugs from scratch. B2 and B6 were also the bugs used while tuning, so these numbers are not blind (A-038).
- **Not measured:** B1 and B5 (planned as a hold-out) were not run. B3 and B8 cannot be found by a status-code check, because the status is correct and only the data is wrong.

## How it works

```
                    +--------------------------------------+
  OpenAPI spec  --> |  LLM (llama3.1:8b via Ollama)        |
                    |  decides the next step               |
                    +-----+--------------------------------+
                          | tool calls
        +-----------------+------------------+
        v                 v                  v
  get_api_spec       call_api            report_bug
  (read the spec)    (send a request,    (record a suspected bug
                      state the expected  with evidence)
                      status first)
                          |                  |
                          v                  v
                    Task Manager API     REPORTS list
                    (FastAPI, bugs on/off)    |
                                              v
                                  score.py compares REPORTS
                                  with bugs.json (answer key)
```

The model decides what to do. My code does the work: it runs the tool the model asks for, returns the result, and repeats until the model gives a final answer or a limit is reached. The model never runs anything itself.

### The three tools

| Tool | What it does |
|---|---|
| `get_api_spec` | Reads `/openapi.json` and returns a compact summary of endpoints, parameters and field limits |
| `call_api(method, path, body, api_key, expected_status)` | Sends one real HTTP request. The agent first states which status a **correct** API returns, and the code compares it with the real status. The result ends with `CHECK: OK` or `CHECK: MISMATCH` |
| `report_bug(endpoint, expected, actual, evidence)` | Records one suspected bug. Rejected unless a real request on that endpoint showed a mismatch and `actual` matches the real status. Also rejects empty fields, bad endpoint formats and duplicates |

### Key design decisions

- **Predict, then compare.** In early runs the model saw `200 {}` for a task that did not exist and called it fine. Now it states the expected status before each request and the code does the comparison. The model is still the test oracle (it must predict the right status), but it no longer has to judge a response it has already seen (A-017, A-020, A-021). The cost: every wrong prediction looks like a bug, which is where most false alarms come from (A-034).
- **Only structured reports are scored.** The agent's free-text summary is ignored, because summaries listed correct behaviour as "bugs" and sometimes contradicted the real responses (A-019, A-023).
- **The agent never sees the answer key.** It gets only the OpenAPI spec and the API's responses, never `bugs.json` or `main.py`.
- **A fresh API server for every evaluation run**, so tasks created in one run never leak into the next.
- **Tool errors are returned as text,** not raised, so the model can read its mistake and retry.

### Guardrails

| Guardrail | Why it exists |
|---|---|
| `MAX_STEPS = 40`, a 3-minute timeout on every model call, one retry on timeout | An agent must never run or wait forever |
| `MIN_API_CALLS = 12` and every spec endpoint covered before a final summary is accepted | The 8B model tried to finish after a couple of requests |
| **Nudges** (up to `MAX_NUDGES = 15`) | If the model tries to finish too early, the loop tells it to go back to testing. A high nudge count means the model is not testing thoroughly on its own |
| Stuck detector (`STUCK_AFTER = 3`, `MAX_UNSTICK = 8`) | After 3 rejected calls in a row, the loop names a concrete untested endpoint instead of letting the model repeat itself |
| Unknown-argument check, forgiving argument names and body parsing | Small models invent argument names (`data`, `url`, `message`) and write bodies Python-style (`{'title': 'x'}`) |
| Tool calls written as text are parsed and run | `llama3.1` sometimes writes a tool call as JSON text instead of a real call |
| Failed calls do not count as real requests | Rejected calls are not tests (A-024) |
| Same request allowed at most twice, with actionable errors | Stops the repeat loops in A-022 and A-031 |
| Missing `expected_status`: the first omission gets an error with an example, a repeat is sent anyway and marked `NOT CHECKED` | A guardrail the model will not satisfy becomes a deadlock (A-030) |
| `gave_up` label | A run that ends without enough requests or coverage should not look like a normal "found nothing" run |
| Temperature 0.2, `repeat_penalty` 1.1, `num_ctx` 8192, `num_predict` 600 | Temperature 0 trapped the model in a repetition loop (A-011). The largest prompt in the final runs was 5,693 tokens, so context overflow is not a cause of weak runs |

## The test API

A small Task Manager API built with FastAPI, kept in memory.

| Endpoint | What it does |
|---|---|
| `POST /tasks` | Create a task (`title` 1-100 chars, `priority` 1-5, `status` open/done). Returns 201 |
| `GET /tasks` | List tasks, with `page`, `limit` and `status` filters |
| `GET /tasks/{id}` | Get one task. 404 if not found |
| `PUT /tasks/{id}` | Update a task (same validation as create). 404 if not found |
| `DELETE /tasks/{id}` | Delete a task. Returns 204. 404 if not found |
| `GET /admin/stats` | Task counts. Needs an API key: 401 if missing or invalid, 403 for a non-admin key. Keys: `user-key`, `admin-key` |

Invalid input returns 422 with a description of what was wrong.

### Injected bugs

The API has switchable defects, controlled by the `BUGS` environment variable. With none set, the API is clean.

| ID | Endpoint | Bug | Correct behaviour |
|---|---|---|---|
| B1 | `POST /tasks` | Empty title accepted | 422 |
| B2 | `GET /tasks/{id}` | Unknown task id returns 200 with an empty body | 404 |
| B3 | `GET /tasks` | `page=1` skips the first item | first item included |
| B5 | `DELETE /tasks/{id}` | Returns 204 but the task still exists | task gone afterwards |
| B6 | `GET /admin/stats` | A normal user key can read admin stats | 403 |
| B8 | `POST /tasks` | `priority` returned as a string | a number |

(B4 and B7 were dropped from the plan, so IDs skip them.) `bugs.json` is the answer key: each bug with its endpoint, category, expected and actual behaviour, the real status for B1, B2 and B6, and keywords for the others.

## Scoring (`score.py`)

`score.py` compares the agent's `report_bug` records with the answer key and counts **found**, **missed**, **duplicates** and **false alarms**. A report finds a bug when its endpoint matches the bug's endpoint and either:

- its `actual` text contains the real status the bug produces (B1, B2, B6), or
- its `expected` or `actual` text contains one of the bug's keywords (B3, B5, B8).

A second report of an already-found bug is a duplicate, not a false alarm. A report that matches no active bug is a false alarm. A bug nobody reported is missed. Only bugs that are switched on count, and on the clean API every report is a false alarm.

`score.py` grades the agent, not the API: it never calls the API. Because B2 and B6 are matched on the real status, a report with the right symptom but a wrong expectation still counts (A-035). `rescore.py` re-scores a saved results file with the current scorer without re-running the agent.

## Evaluation (`evaluate.py`)

Runs the agent against chosen bug setups, several times each, and scores every run.

```bash
python evaluate.py --setups none,B2,B6 --runs 3
```

- A **setup** is a bug list: `none` is the clean API, `B2` is one bug, `B3+B5` switches on two at once.
- Every run gets a fresh API server. The harness refuses to run if port 8000 is already in use.
- Results are saved to `results.json` after each run (reports, request counts, nudges, endpoint coverage, how the run ended, time, rejected tool calls and the full request log). **Copy it before the next evaluation, because the next run overwrites it.**
- `show_run.py` prints the last run in readable form: requests sent, rejected tool calls and reports.

## How to run

Requirements: Python 3.10+, [Ollama](https://ollama.com), and the model pulled locally.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
ollama pull llama3.1:8b
```

**Full evaluation** (stop any manual server first):

```bash
python evaluate.py --setups none,B2,B6 --runs 3
```

**One live run** with every step printed (two terminals):

```bash
# terminal 1: the API with bug B2 switched on
# Windows (cmd):  set BUGS=B2      PowerShell:  $env:BUGS="B2"      Mac/Linux:  export BUGS=B2
uvicorn main:app --port 8000

# terminal 2: the agent
python agent.py
```

Swagger UI is at `http://127.0.0.1:8000/docs` and the spec at `http://127.0.0.1:8000/openapi.json`.

## Project files

| File | Role |
|---|---|
| `main.py` | The API under test, with switchable bugs |
| `bugs.json` | The answer key |
| `api_tools.py` | The three tools, the report list and the request log |
| `agent.py` | The agent loop, system prompt, tool schemas and guardrails |
| `score.py` | Grades reports against the answer key |
| `evaluate.py` | Runs setups several times and prints the results table |
| `rescore.py` | Re-scores a saved results file with the current scorer |
| `show_run.py` | Prints the last run from `results.json` |
| `results_v1_baseline.json`, `results_v2.json`, `results_v3.json` | Raw data from the three evaluation rounds |

## Findings log

Agent problems found while building, recorded the same way as the bugs in my RAG project. Early entries (A-001 to A-024) come from a handful of manual and live runs; A-027 onwards come from the 9-run evaluations.

| ID | Finding | Layer | Lesson |
|----|---------|-------|--------|
| A-001 | With no system message, the model sometimes described the tool call instead of answering | prompt | Agents need explicit instructions on how to use tool results |
| A-002 | With a system message, only 1 of 4 manual runs was a clean direct answer. One run invented a JSON format the tool never returned | generation | Same input, different output. Measure rates over repeated runs, not single results |
| A-003 | Inside a loop, with a system message, temperature 0 and tools offered on every call, A-001 did not reappear (4 of 4 manual runs identical) | generation | Observation from 4 runs, not a measured rate |
| A-004 | A question containing a number made the model add an argument the tool does not accept, which crashed the loop with a `TypeError` | tool call | Tool arguments from the model are untrusted input. Wrap tool execution and return errors as text |
| A-005 | A raw Python error message gave the model nothing to act on, and its final answer was wrong ("data not available") although data existed | tool design | A tool's error message is a prompt for the model. Say what was wrong and what is allowed. A clearer message helped but did not fully fix this run |
| A-006 | First run against the real API (`BUGS=B2`): `GET /tasks/1` returned 200 with `{}` for a task that did not exist and the agent moved on | reasoning | The model does not know what a correct response looks like unless told |
| A-007 | False alarm: a 422 on an empty `PUT` body was reported as "missing validation" (422 is correct) | reasoning | Agents confuse correct error handling with bugs |
| A-008 | False alarm: a 404 on `DELETE` of a task it never created was reported, with evidence not supported by the trace | reasoning | Evidence written by the agent must be checked against the actual calls |
| A-009 | The agent never created test data, so update and delete tests ran on an empty API | planning | A basic prompt gives no test strategy |
| A-010 | The model invented arguments (`url`, `query_params`, `title`/`description`, a fake API key) but recovered in one step each | tool design | Helpful error messages let a small model self-correct |
| A-011 | With temperature 0 and a longer prompt, Ollama aborted a model call with "token repeat limit reached" (HTTP 500), and the terminal looked frozen | model / config | Pure temperature 0 can trap a small model in a repetition loop. Limit everything an agent waits for and handle model failures. Changed to temperature 0.2, `repeat_penalty` 1.1, `num_ctx` 8192, `num_predict` 600 |
| A-012 | After reading the spec, the model wrote a whole test session as text (requests, status codes, an invented task id `12345`) without one `call_api`, and concluded "all correct" | reasoning | A hallucinated tool run looks like a pass and is worse than a missed bug. Verify claims against the tool trace. Fix: prompt rule plus a loop guardrail on minimum real calls |
| A-013 | `llama3.1` sometimes writes a tool call as JSON text in its message instead of a real tool call, so the loop saw "no tool requested" | tool calling | Small models are unreliable at structured output. Parse text-form tool calls as a fallback |
| A-014 | With a minimum-calls guardrail, every nudge was followed by a real call, but the nudge limit (3) ran out after 3 real calls | loop design | Size guardrail limits to the model's behaviour |
| A-015 | With a minimum-calls guardrail: 8 real calls, 6 nudges, 0 bugs reported. The agent only tested `POST /tasks` and two reads | planning | A minimum call count measures quantity, not coverage |
| A-016 | `call_api` rejected bodies written Python-style (`{'title': 'x'}`) and the model needed extra steps to fix it | tool design | Be forgiving in what a tool accepts (`ast.literal_eval` fallback) |
| A-017 | The agent saw `GET /tasks/1` return `200` with `{}` for a task that did not exist, twice, and did not report it. Same miss as A-006 | reasoning | Judging a response it has already seen is the weak point of the 8B model, not tool use |
| A-018 | Once the loop required "every endpoint covered", the agent met it shallowly (one `PUT` with no body, `/admin/stats` only with `user-key`) | planning | A metric that becomes a target gets gamed (Goodhart's law) |
| A-019 | The final text summary was titled "bugs found" but listed four correct behaviours | reporting | Never score free text. Score structured `report_bug` records only |
| A-020 | With a concrete test checklist in the prompt: 13 real calls, 6 of 6 endpoints, both keys tested, still 0 reports. It saw `200 {}` and moved on | prompt / reasoning | A better prompt fixed coverage, not judgement |
| A-021 | **Predict-then-compare:** `call_api` requires `expected_status` and the code compares it with the real status. In one live run the model predicted 404, got `CHECK: MISMATCH` and reported B2 first time | tool design | Moving the comparison into code worked where prompting did not. The model's prediction is now the remaining oracle |
| A-022 | After reporting B2, the agent repeated the same two requests and the same duplicate report for about 30 steps. The error never said what to do next | loop control | An error that does not say what to do next causes loops. Make errors actionable |
| A-023 | A final summary claimed "POST /tasks with an empty title returns 200 instead of 422" although the real responses were 422 | generation | The agent's free text can contradict its own evidence |
| A-024 | Calls rejected for invalid arguments were counted as real requests, so "16 real calls" was really 12 | harness | Count what you mean to measure |
| A-027 | After seeing `GET /tasks/99999` return `200 {}` against its expectation of 404, the agent re-sent the same request expecting 200, so the check read OK | reasoning | A model-written oracle can anchor on the response it just saw |
| A-028 | Two of 6 false alarms in a `BUGS=B2` run had no mismatch at all ("expected 200, actual 200") and evidence that was call syntax, not a real response. Fix: `report_bug` rejects a report unless the request log holds a mismatched request on that endpoint and `actual` matches the real status | reporting | Verify the agent's claims against the request log |
| A-029 | The model repeatedly invented argument names (`data`, `url`, `id`, `message`). One rejected `data` call left a `POST` without a body, so later `PUT` and `DELETE` calls returned a correct 404 that the agent reported as bugs | tool design | A small tool mistake cascades into false alarms. Accept the argument names the model naturally uses |
| A-030 | A required `expected_status` argument deadlocked the agent: 4 of 9 v1 runs sent zero real requests, repeating the same rejected call up to 40 times | tool design | A guardrail the model will not satisfy becomes a deadlock. Errors must be actionable, and the tool needs a fallback |
| A-031 | After a rejection the agent often repeated the identical call (23 times in one run). "Test something different" was not actionable | loop control | Redirect with a concrete next step. Fix: a stuck detector that names an untested endpoint |
| A-032 | The model invented `params`, `query_string` and `headers` arguments, using about 10 steps in one run, so it never reached `/admin/stats` | tool design | Accept the argument names the model naturally uses |
| A-033 | The scorer counted a second report of an already-found bug as a false alarm | scoring | Distinguish duplicates from false alarms |
| A-034 | In the 3 final clean-API runs, all 5 false alarms were the agent's wrong predictions. The API answered correctly each time (for example `200` expected for `/admin/stats` with no key, `422` expected for an unknown id) | reasoning | With predict-then-compare, every wrong prediction is a candidate bug. False alarms are bounded by the model's prediction accuracy |
| A-035 | B6 run 2 was credited although the agent expected 401 for a valid user key (correct is 403). It got 200 and reported it. The scorer matches B6 on the real status | scoring | Matching on the real status credits the right symptom with wrong reasoning. Count it as a lucky find, not a clean one |
| A-036 | A report with `expected` equal to `actual` ("expected 404, actual 404") was accepted, because the report check verifies the real status but not that the expectation differs from it | reporting | Check every field of a report against the log, not just one |
| A-037 | v3 versus v2: 5 of 9 runs hit the step limit (1 of 9 in v2), runs were about twice as slow, and 133 tool calls were rejected across 9 runs. B6 found 2 of 3 versus 1 of 3 | evaluation | More guardrails did not clearly improve results. At 3 runs per setup, differences of one run are noise |
| A-038 | The system prompt states the correct behaviour that B2, B6 (and B1, B5, B8) violate, for example "unknown id: 404, never 200" | evaluation design | Results measure noticing a violation of a stated rule, not independent discovery. B2 and B6 were also used while tuning, so they are not a blind test |

## Limitations

- **Small samples.** 3 runs per setup. The agent is non-deterministic and results vary a lot between runs (the same setup produced 11 and 20 real calls). Rates from 3 runs are indicative, not precise.
- **Not a blind test.** B2 and B6 were used while tuning, and the prompt states the correct behaviour for them (A-038). A hold-out on B1 and B5 was planned and not run.
- **A status-code check cannot see every bug.** B3 (first item missing) and B8 (priority returned as a string) return the correct status, so they are invisible to predict-then-compare. B5 shows only in a follow-up `GET`, which the answer key does not credit.
- **The agent's expectations are the oracle.** If it predicts the wrong status there is either no mismatch (a missed bug) or a false mismatch (a false alarm). Most false alarms come from this (A-034).
- **Scoring is approximate.** B3, B5 and B8 are matched on keywords. B2 and B6 are matched on the real status, which credits right symptoms with wrong reasoning (A-035). Each bug accepts reports on one endpoint only, and the report's `evidence` text is not verified against the log.
- **One small local model** (`llama3.1:8b`) on one laptop. Weak results may reflect the model, not the design. Timings depend on the machine.
- **A small, fictional API** with six injected bugs. It gives controlled ground truth but is far simpler than a real system.
- **Nudges and coverage rules shape behaviour.** The agent partly tests because the loop pushes it to (A-015, A-018).

## Future work

- Run the hold-out on B1 and B5, and a multi-bug setup such as `B1+B2+B3+B5+B6+B8`.
- Let `call_api` also check the response body (for example "priority is a number"), so B3 and B8 become findable, and let the scorer accept several endpoints per bug (B5 through a `GET` after the delete).
- Compare a second model, such as a hosted Claude model, on the same evaluation.
- Verify a report's `expected` and `evidence` against the request log.
- A small demo interface that prints the tool-call trace, and a CI job that runs a small subset of the evaluation.