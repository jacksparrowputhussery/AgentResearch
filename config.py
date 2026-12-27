"""All tunables in one place. Every value can be overridden by an environment variable."""
import os

from dotenv import load_dotenv

load_dotenv()

# Writer and judge are different models: they get separate rate-limit budgets,
# and a model is a lenient grader of its own output.
WRITER_MODEL = os.getenv("WRITER_MODEL", "openai/gpt-oss-120b")
JUDGE_MODEL = os.getenv("JUDGE_MODEL", "openai/gpt-oss-20b")
PROMPT_VERSION = "2"  # bump when a prompt changes so traces can be compared

MAX_TOPIC_CHARS = 300
MAX_SOURCES = 4
PASSAGE_CHARS = 700
PASSAGES_PER_SOURCE = 2
MIN_GROUNDEDNESS = float(os.getenv("MIN_GROUNDEDNESS", "0.8"))

CACHE_TTL_SECONDS = int(os.getenv("CACHE_TTL_SECONDS", "3600"))
MAX_RUNS_PER_HOUR = int(os.getenv("MAX_RUNS_PER_HOUR", "30"))

RUNS_DB = os.getenv("RUNS_DB", "runs.db")
RETENTION_DAYS = int(os.getenv("RETENTION_DAYS", "30"))

# USD per million tokens (input, output), from Groq's model page in December 2026.
PRICES = {"openai/gpt-oss-120b": (0.33, 0.71), "openai/gpt-oss-20b": (0.17, 0.36)}

# Share of runs with each diagnosis above which /metrics raises an alert.
ALERT_RATES = {"error": 0.05, "unverified": 0.10, "generation": 0.15,
               "retrieval": 0.30, "retrieval_and_generation": 0.10}
ALERT_MIN_RUNS = 20


def require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value
