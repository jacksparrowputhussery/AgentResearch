"""Research pipeline shared by the API, the Streamlit app and the evals.

search -> read -> grade evidence -(insufficient: search again once)-> write -> judge
                                              -(ungrounded: rewrite once)-> diagnose
"""
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

from langsmith import traceable

import agents
import config
import store
import tools
from tracing import Trace


class RateLimited(Exception):
    pass


@dataclass
class Result:
    topic: str
    run_id: str
    report: str = ""
    queries: list[str] = field(default_factory=list)
    retrieved: list[tools.Source] = field(default_factory=list)  # everything found
    sources: list[tools.Source] = field(default_factory=list)  # what the writer was given
    evidence_sufficient: bool | None = None
    evidence_missing: str = ""
    verdict: agents.Verdict | None = None
    groundedness: float | None = None
    invalid_citations: list[int] = field(default_factory=list)
    diagnosis: str = ""
    stages: list[dict] = field(default_factory=list)
    total_tokens: int = 0
    cost_usd: float = 0.0
    error: str = ""
    cached: bool = False


DIAGNOSES = {
    "ok": "Evidence was sufficient and the report is grounded in it.",
    "retrieval": "The report sticks to its sources, but the sources did not cover the topic.",
    "generation": "The sources covered the topic, but the report made unsupported claims, "
                  "cited sources that don't exist, or missed the question.",
    "retrieval_and_generation": "The sources were insufficient and the report also went beyond them.",
    "error": "A search or model provider failed.",
    "unverified": "An automatic check failed to run, so this report has not been fully verified.",
}


def cited_ids(report: str) -> set[int]:
    groups = re.findall(r"\[(\d+(?:\s*,\s*\d+)*)\]", report)
    return {int(n) for group in groups for n in group.split(",")}


def groundedness(verdict: agents.Verdict) -> float:
    if not verdict.claims:
        return 0.0
    return sum(c.supported for c in verdict.claims) / len(verdict.claims)


def diagnose(sufficient, verdict, grounded, invalid_citations) -> str:
    if sufficient is None or verdict is None:
        return "unverified"
    generation_ok = (
        grounded >= config.MIN_GROUNDEDNESS and not invalid_citations and verdict.answers_topic
    )
    if sufficient:
        return "ok" if generation_ok else "generation"
    # With poor evidence, failing to answer is retrieval's fault; making things up is not.
    faithful = grounded >= config.MIN_GROUNDEDNESS and not invalid_citations
    return "retrieval" if faithful else "retrieval_and_generation"


def _retrieve(query: str, topic: str, known: list[tools.Source], trace: Trace) -> list[tools.Source]:
    with trace.stage("search") as rec:
        seen = {s.url for s in known}
        found = [s for s in tools.web_search(query) if s.url not in seen]
        for i, source in enumerate(found, start=len(known) + 1):
            source.id = i
        rec["results"] = len(found)
    with trace.stage("read") as rec:
        with ThreadPoolExecutor(max_workers=config.MAX_SOURCES) as pool:
            found = list(pool.map(lambda s: tools.add_evidence(s, topic), found))
        rec["pages_read"] = sum(s.fetch_error is None for s in found)
        rec["pages_failed"] = sum(s.fetch_error is not None for s in found)
    return known + found


def _grade(topic: str, sources: list[tools.Source], trace: Trace):
    """Returns None if the grader itself fails: the report is still useful, just unverified."""
    try:
        with trace.stage("grade") as rec:
            grade = agents.grade_evidence(topic, sources, rec)
            rec.update(sufficient=grade.sufficient, relevant=len(grade.relevant_source_ids))
            return grade
    except Exception:
        return None


def _judge(topic: str, sources: list[tools.Source], report: str, trace: Trace):
    try:
        with trace.stage("judge") as rec:
            verdict = agents.judge_report(topic, sources, report, rec)
            rec.update(groundedness=groundedness(verdict), score=verdict.score)
            return verdict
    except Exception:
        return None


@traceable(name="research_pipeline")
def _run(topic: str, on_step: Callable[[str], None], trace: Trace, result: Result) -> None:
    """Fills in result as it goes, so a crash still leaves a record of how far it got."""
    on_step("search")
    result.queries.append(topic)
    sources = result.retrieved = _retrieve(topic, topic, [], trace)
    on_step("grade")
    grade = _grade(topic, sources, trace) if sources else None
    if not sources or (grade and not grade.sufficient and grade.better_query.strip()):
        on_step("search")
        query = grade.better_query if grade else f"{topic} overview"
        before = len(sources)
        result.queries.append(query)
        sources = result.retrieved = _retrieve(query, topic, sources, trace)
        if len(sources) > before:
            on_step("grade")
            grade = _grade(topic, sources, trace)

    result.sources = sources
    if grade:
        result.evidence_sufficient = grade.sufficient
        result.evidence_missing = grade.missing
        sources = [s for s in sources if s.id in grade.relevant_source_ids]
        result.sources = sources

    if not sources:
        # Nothing usable: say so instead of letting the model answer from memory.
        result.evidence_sufficient = False
        result.report = "No relevant sources were found for this topic, so no report was written."
        result.diagnosis = "retrieval"
    else:
        on_step("write")
        with trace.stage("write") as rec:
            report = agents.write_report(topic, sources, rec)
        on_step("judge")
        verdict = _judge(topic, sources, report, trace)
        valid = {s.id for s in sources}
        bad = cited_ids(report) - valid
        if verdict and (groundedness(verdict) < config.MIN_GROUNDEDNESS or bad):
            problems = [f"- Unsupported claim: {c.claim}" for c in verdict.claims if not c.supported]
            problems += [f"- [{i}] is not a source id" for i in sorted(bad)]
            feedback = "\nA previous draft had these errors. Do not repeat them:\n" + "\n".join(problems)
            on_step("write")
            with trace.stage("rewrite") as rec:
                revised = agents.write_report(topic, sources, rec, feedback)
            on_step("judge")
            revised_verdict = _judge(topic, sources, revised, trace)
            # Keep the rewrite only if it was checked and is at least as grounded.
            if revised_verdict and groundedness(revised_verdict) >= groundedness(verdict):
                report, verdict = revised, revised_verdict
                bad = cited_ids(report) - valid

        result.verdict = verdict
        result.groundedness = groundedness(verdict) if verdict else None
        result.invalid_citations = sorted(bad)
        result.diagnosis = diagnose(
            result.evidence_sufficient, verdict, result.groundedness, result.invalid_citations
        )
        # Built from data, so the URLs cannot be hallucinated.
        links = "\n".join(f"{s.id}. {s.title}: <{s.url}>" for s in sources)
        result.report = f"{report}\n\n## Sources\n\n{links}"



_lock = threading.Lock()
_cache: dict[str, tuple[float, Result]] = {}
_recent_runs: deque[float] = deque()


def run_research_pipeline(topic: str, on_step: Callable[[str], None] = lambda step: None) -> Result:
    """Cached, rate-limited entry point. State is per process; use Redis to share it across several."""
    topic = " ".join(topic.split())
    if not topic or len(topic) > config.MAX_TOPIC_CHARS:
        raise ValueError(f"Topic must be 1 to {config.MAX_TOPIC_CHARS} characters")
    key, now = topic.lower(), time.time()
    with _lock:
        for old in [k for k, (at, _) in _cache.items() if now - at >= config.CACHE_TTL_SECONDS]:
            del _cache[old]
        if key in _cache:
            hit = _cache[key][1]
            return Result(**{**hit.__dict__, "cached": True})
        while _recent_runs and now - _recent_runs[0] >= 3600:
            _recent_runs.popleft()
        if len(_recent_runs) >= config.MAX_RUNS_PER_HOUR:
            raise RateLimited("Hourly limit reached. Please try again later.")
        _recent_runs.append(now)
    trace = Trace()
    result = Result(topic=topic, run_id=trace.run_id)
    try:
        _run(topic, on_step, trace, result)
    except Exception as exc:
        result.diagnosis, result.error = "error", f"{type(exc).__name__}: {exc}"[:500]
        raise
    finally:
        result.stages = trace.stages
        result.total_tokens = trace.total_tokens
        result.cost_usd = trace.cost_usd
        trace.event(
            "run_complete",
            diagnosis=result.diagnosis,
            groundedness=result.groundedness,
            ms=sum(s["ms"] for s in trace.stages),
            total_tokens=result.total_tokens,
            cost_usd=result.cost_usd,
        )
        store.save(result)
    if result.diagnosis == "ok":  # never pin a bad answer for an hour
        with _lock:
            _cache[key] = (now, result)
    return result


def record_feedback(run_id: str, helpful: bool, comment: str = "") -> bool:
    """Store a user's vote. An unhelpful answer is also dropped from the cache."""
    if not helpful:
        with _lock:
            for key in [k for k, (_, r) in _cache.items() if r.run_id == run_id]:
                del _cache[key]
    return store.add_feedback(run_id, helpful, comment)


if __name__ == "__main__":
    final = run_research_pipeline(input("Enter a research topic: "), on_step=print)
    print(f"\n{final.report}\n\nDiagnosis: {final.diagnosis} (groundedness: {final.groundedness})")
