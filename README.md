# AgentResearch

Give it a topic. It searches the web, writes a cited report, and checks the report against its sources.

```
search + read → grade evidence → write → fact-check → diagnose
     ↑______________|              ↑__________|
   insufficient: one more search   unsupported: one rewrite
```

It is a fixed workflow with two conditional loops, not a set of autonomous agents. An earlier version used
ReAct agents; they were removed because they spent extra model calls choosing between one tool.

## Was it retrieval or generation?

Every run gets a `diagnosis`:

| Evidence sufficient? | Report grounded? | Diagnosis |
|---|---|---|
| yes | yes | `ok` |
| no | yes | `retrieval` |
| yes | no | `generation` |
| no | no | `retrieval_and_generation` |
| a check failed to run | | `unverified` |

Evidence is graded before writing. Groundedness is the share of key claims that the judge finds supported by
the sources they cite. Citation ids are also checked in code.

`python -m evals.run_eval` separates the two offline: it measures whether expected facts were retrieved, then
gives the writer known-good evidence and measures whether the facts survive. It uses real API quota.

## Investigating a wrong answer

Every run, including failed ones, is saved with its searches, evidence, report, verdict and timings.

1. Get the run id from the UI's "Run trace" panel, or from `/feedback` votes.
2. `python debug_run.py RUN_ID` shows which sources were used or dropped and which claims failed.
3. `python debug_run.py RUN_ID --replay` rewrites the report from the same evidence, so a prompt or model fix
   can be tested without search results changing underneath it.
4. `python debug_run.py RUN_ID --eval-case` prints a golden-set entry to complete, so the bug stays fixed.

`GET /metrics` reports diagnosis rates, p50/p95 latency, cost, votes and threshold alerts.
`python -m evals.run_judge_eval` tests the judge itself on claims with known labels.

## Run

```
cp .env.example .env            # add your keys
pip install -r requirements-dev.txt
streamlit run app.py            # UI
uvicorn main:app                # API: POST /research with an X-API-Key header
pytest                          # offline, no keys needed
```

## Observability

Each stage logs one JSON line with a shared `run_id`: latency, status, model, prompt version, tokens, pages
read and failed, and groundedness. Set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` to store full prompts
and outputs in LangSmith.

## Known limits

- The judge is an LLM and is tested on only 12 synthetic claims, not on human-labelled reports.
- The golden set has six cases, enough to catch breakage but not to compare models.
- Passages are ranked by word overlap, so paraphrases can be missed. Embeddings or a reranker would help.
- The cache and rate limit live in one process. Several instances would need Redis.
- Run records use SQLite. Free hosting tiers wipe it on restart, and the UI and API keep separate copies.
- Alerts appear in `/metrics`, but nothing sends them to anyone yet.
- Delimiting web text reduces prompt injection but does not prevent it.
- The SSRF check resolves DNS separately from the request, so DNS rebinding remains possible.
