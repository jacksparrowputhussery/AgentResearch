"""Component-level evaluation. Uses real Groq and Tavily quota.

    python -m evals.run_eval

context_recall  share of expected facts present in the retrieved evidence -> measures RETRIEVAL
oracle_recall   share present in a report written from known-good evidence -> measures GENERATION
answer_recall   share present in the end-to-end report

Low context_recall with high oracle_recall means fix retrieval. The reverse means fix the
prompt or model. The unanswerable case passes if the pipeline does not report "ok".
"""
import json
import sys
from pathlib import Path

import agents
import config
from pipeline import run_research_pipeline
from tools import Source

THRESHOLD = 0.8


def recall(facts: list[list[str]], text: str) -> float:
    text = text.lower()
    return sum(any(alias in text for alias in aliases) for aliases in facts) / len(facts)


def main() -> int:
    cases = json.loads((Path(__file__).parent / "golden.json").read_text())
    rows, failed = [], False
    for case in cases:
        try:
            result = run_research_pipeline(case["topic"])
            row = {"id": case["id"], "diagnosis": result.diagnosis, "groundedness": result.groundedness}
            if case.get("unanswerable"):
                row["abstained"] = result.diagnosis != "ok"
                failed |= not row["abstained"]
            else:
                facts = case["facts"]
                gold = Source(id=1, title="Reference", url="", snippet="", evidence=case["gold_context"])
                row["context_recall"] = recall(facts, " ".join(s.evidence for s in result.sources))
                row["oracle_recall"] = recall(facts, agents.write_report(case["topic"], [gold], {}))
                row["answer_recall"] = recall(facts, result.report)
        except Exception as exc:
            row, failed = {"id": case["id"], "error": f"{type(exc).__name__}: {exc}"[:200]}, True
        rows.append(row)
        print(json.dumps(row), flush=True)

    summary = {"writer": config.WRITER_MODEL, "judge": config.JUDGE_MODEL, "prompt": config.PROMPT_VERSION}
    for metric in ("context_recall", "oracle_recall", "answer_recall"):
        values = [r[metric] for r in rows if metric in r]
        summary[metric] = round(sum(values) / len(values), 2) if values else None
        failed |= not values or summary[metric] < THRESHOLD
    print(json.dumps({"summary": summary, "passed": not failed}))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
