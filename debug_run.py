"""Investigate a bad answer.

    python debug_run.py RUN_ID                  what the pipeline saw and decided
    python debug_run.py RUN_ID --replay         rewrite from the SAME evidence and judge it again
    python debug_run.py RUN_ID --eval-case      print a golden.json entry to complete by hand

RUN_ID can also be the path of a run file downloaded from the UI. --replay uses Groq quota.
"""
import argparse
import json
import sys
from pathlib import Path

import agents
import pipeline
import store
from tools import Source
from tracing import Trace


def load(ref: str) -> dict | None:
    path = Path(ref)
    return json.loads(path.read_text()) if path.suffix == ".json" else store.get(ref)


def show(run: dict) -> None:
    print(f"Topic:      {run['topic']}\nDiagnosis:  {run['diagnosis']}\nSearches:   {run['queries']}")
    if run["error"]:
        print(f"Failed:     {run['error']}")
    print(f"Evidence:   sufficient={run['evidence_sufficient']}  missing={run['evidence_missing'] or '-'}")
    used = {s["id"] for s in run["sources"]}
    for s in run["retrieved"]:
        print(f"  [{s['id']}] {'used   ' if s['id'] in used else 'dropped'} {s['url']}  {s['fetch_error'] or ''}")
    if run["verdict"]:
        print(f"Claims:     groundedness={run['groundedness']:.2f}")
        for c in run["verdict"]["claims"]:
            print(f"  {'ok ' if c['supported'] else 'BAD'} {c['source_ids']} {c['claim']}")
    print("Stages:")
    for s in run["stages"]:
        print(f"  {s['stage']:<8} {s['status']:<6} {s['ms']:>6} ms  {s.get('model', '')} {s.get('finish_reason') or ''}")
    print(f"User said:  {run.get('user_feedback')}\n\n{run['report']}")


def replay(run: dict) -> None:
    sources = [Source(**s) for s in run["sources"]]
    if not sources:
        print("No evidence was kept, so there is nothing to replay: this is a retrieval problem.")
        return
    trace = Trace()
    with trace.stage("write") as rec:
        report = agents.write_report(run["topic"], sources, rec)
    with trace.stage("judge") as rec:
        verdict = agents.judge_report(run["topic"], sources, report, rec)
    bad = sorted(pipeline.cited_ids(report) - {s.id for s in sources})
    grounded = pipeline.groundedness(verdict)
    diagnosis = pipeline.diagnose(run["evidence_sufficient"], verdict, grounded, bad)
    print(f"{report}\n\nBefore: {run['diagnosis']} (groundedness {run['groundedness']})")
    print(f"Replay: {diagnosis} (groundedness {grounded:.2f}) on identical evidence")


def eval_case(run: dict) -> None:
    print(json.dumps({
        "id": f"prod-{run['run_id'][:8]}",
        "topic": run["topic"],
        "facts": [["FILL IN: text a correct answer must contain"]],
        "gold_context": "FILL IN: correct reference text from a source you trust",
    }, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("run")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--replay", action="store_true")
    mode.add_argument("--eval-case", action="store_true")
    args = parser.parse_args()
    run = load(args.run)
    if not run:
        print("Run not found.")
        return 1
    (replay if args.replay else eval_case if args.eval_case else show)(run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
