"""Per-run trace: one JSON log line per stage, all sharing a run_id.

Set LANGSMITH_TRACING=true and LANGSMITH_API_KEY to also store full prompts and
outputs in LangSmith. Local logs deliberately leave out the topic and content.
"""
import json
import logging
import time
import uuid
from contextlib import contextmanager

import config

logger = logging.getLogger("agentresearch")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


class Trace:
    def __init__(self):
        self.run_id = uuid.uuid4().hex
        self.stages: list[dict] = []

    @contextmanager
    def stage(self, name: str):
        record = {"run_id": self.run_id, "stage": name, "status": "ok"}
        start = time.perf_counter()
        try:
            yield record
        except Exception as exc:
            record.update(status="error", error=type(exc).__name__)
            raise
        finally:
            record["ms"] = round((time.perf_counter() - start) * 1000)
            self.stages.append(record)
            logger.info(json.dumps(record))

    def event(self, name: str, **fields):
        logger.info(json.dumps({"run_id": self.run_id, "event": name, **fields}))

    @property
    def total_tokens(self) -> int:
        return sum(s.get("input_tokens", 0) + s.get("output_tokens", 0) for s in self.stages)

    @property
    def cost_usd(self) -> float:
        """Model cost only. Models missing from config.PRICES count as zero."""
        total = 0.0
        for s in self.stages:
            price_in, price_out = config.PRICES.get(s.get("model"), (0, 0))
            total += s.get("input_tokens", 0) * price_in + s.get("output_tokens", 0) * price_out
        return round(total / 1e6, 6)
