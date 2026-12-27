"""Saved run records and user feedback, so a bad answer can be investigated later.

SQLite needs no setup, but free hosting tiers wipe the disk on restart, and separate deployments
do not share it. Point RUNS_DB at a persistent disk, or move this module to Postgres.
"""
import json
import logging
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict

import config

logger = logging.getLogger("agentresearch")

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, created REAL, diagnosis TEXT, groundedness REAL,
    ms INTEGER, tokens INTEGER, cost_usd REAL, record TEXT);
CREATE TABLE IF NOT EXISTS feedback (
    run_id TEXT PRIMARY KEY, created REAL, helpful INTEGER, comment TEXT);
"""


def _connect():
    db = sqlite3.connect(config.RUNS_DB, timeout=5)
    db.executescript(SCHEMA)
    return closing(db)


def to_record(result) -> dict:
    record = asdict(result)
    record["verdict"] = result.verdict and result.verdict.model_dump()
    return record


def save(result) -> None:
    """Never raises: losing a record is better than losing the user's report."""
    try:
        cutoff = time.time() - config.RETENTION_DAYS * 86400
        with _connect() as db, db:
            db.execute("DELETE FROM runs WHERE created < ?", (cutoff,))
            db.execute("DELETE FROM feedback WHERE created < ?", (cutoff,))
            db.execute(
                "INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)",
                (result.run_id, time.time(), result.diagnosis, result.groundedness,
                 sum(s["ms"] for s in result.stages), result.total_tokens, result.cost_usd,
                 json.dumps(to_record(result))),
            )
    except (sqlite3.Error, OSError):
        logger.exception("could not save run %s", result.run_id)


def get(run_id: str) -> dict | None:
    with _connect() as db:
        run = db.execute("SELECT record FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        vote = db.execute("SELECT helpful, comment FROM feedback WHERE run_id = ?", (run_id,)).fetchone()
    if not run:
        return None
    feedback = {"helpful": bool(vote[0]), "comment": vote[1]} if vote else None
    return {**json.loads(run[0]), "user_feedback": feedback}


def add_feedback(run_id: str, helpful: bool, comment: str = "") -> bool:
    """Returns False if the run is unknown. A second vote replaces the first."""
    with _connect() as db, db:
        if not db.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone():
            return False
        db.execute("INSERT OR REPLACE INTO feedback VALUES (?,?,?,?)",
                   (run_id, time.time(), int(helpful), comment))
    return True


def metrics(hours: int = 24) -> dict:
    since = time.time() - hours * 3600
    with _connect() as db:
        rows = db.execute(
            "SELECT diagnosis, groundedness, ms, tokens, cost_usd FROM runs WHERE created >= ?", (since,)
        ).fetchall()
        votes = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(helpful = 0), 0) FROM feedback WHERE created >= ?", (since,)
        ).fetchone()
    total = len(rows)
    if not total:
        return {"hours": hours, "runs": 0, "alerts": []}
    counts: dict[str, int] = {}
    for row in rows:
        counts[row[0]] = counts.get(row[0], 0) + 1
    rates = {name: round(n / total, 3) for name, n in sorted(counts.items())}
    grounded = [row[1] for row in rows if row[1] is not None]
    latency = sorted(row[2] for row in rows)

    alerts = []
    if total >= config.ALERT_MIN_RUNS:  # a few runs are too noisy to alert on
        alerts = [
            f"{name}: {rates[name]:.0%} of runs (limit {limit:.0%})"
            for name, limit in config.ALERT_RATES.items()
            if rates.get(name, 0) > limit
        ]
    return {
        "hours": hours,
        "runs": total,
        "diagnosis_rates": rates,
        "mean_groundedness": round(sum(grounded) / len(grounded), 3) if grounded else None,
        "latency_ms": {"p50": latency[(total - 1) // 2], "p95": latency[-(-95 * total // 100) - 1]},
        "tokens": sum(row[3] for row in rows),
        "cost_usd": round(sum(row[4] for row in rows), 4),
        "feedback": {"votes": votes[0], "unhelpful": votes[1]},
        "alerts": alerts,
    }
