import logging
import os
import secrets

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

import config
import store
from pipeline import RateLimited, record_feedback, run_research_pipeline

app = FastAPI(title="AgentResearch")


def check_api_key(x_api_key: str = Header(default="")):
    expected = os.getenv("API_KEY")
    if not expected:  # fail closed: this endpoint spends money
        raise HTTPException(503, "API_KEY is not configured on the server")
    if not secrets.compare_digest(x_api_key.encode(), expected.encode()):
        raise HTTPException(401, "Invalid or missing X-API-Key header")


class ResearchRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=config.MAX_TOPIC_CHARS, pattern=r"\S")


@app.get("/")
def home():
    return {"message": "AgentResearch API running"}


@app.post("/research", dependencies=[Depends(check_api_key)])
def research(request: ResearchRequest):
    try:
        result = run_research_pipeline(request.topic)
    except RateLimited as exc:
        raise HTTPException(429, str(exc))
    except Exception:
        logging.getLogger("agentresearch").exception("research failed")
        raise HTTPException(502, "A search or model provider failed. Please try again.")
    return {
        **store.to_record(result),
        "feedback": result.verdict and result.verdict.summary,
    }


class Feedback(BaseModel):
    run_id: str = Field(max_length=64)
    helpful: bool
    comment: str = Field(default="", max_length=1000)


@app.post("/feedback", dependencies=[Depends(check_api_key)])
def feedback(vote: Feedback):
    if not record_feedback(vote.run_id, vote.helpful, vote.comment):
        raise HTTPException(404, "Run not found")
    return {"saved": True}


@app.get("/runs/{run_id}", dependencies=[Depends(check_api_key)])
def get_run(run_id: str):
    run = store.get(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    return run


@app.get("/metrics", dependencies=[Depends(check_api_key)])
def get_metrics(hours: int = Query(default=24, ge=1, le=720)):
    return store.metrics(hours)
