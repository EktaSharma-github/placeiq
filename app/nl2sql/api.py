"""REST endpoints for the text-to-SQL assistant (mounted by app/main.py)."""

import hashlib
from typing import Callable

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import llm
from .guard import MAX_QUESTION_CHARS, RateLimiter
from .knowledge import RED_TEAM_PROMPTS, SUGGESTED_QUESTIONS
from .service import ANALYST_ROLE, EXAMPLE_COUNT, MAX_ROWS, STATEMENT_TIMEOUT, AskService

SECURITY_LAYERS = [
    {"layer": "Input guard", "what": "Blocks prompt-injection, write-intent and personal-data requests before "
                                     "anything reaches the AI model."},
    {"layer": "Fenced system prompt", "what": "The question is passed as data inside <question> tags; the model "
                                              "may only answer with one SELECT."},
    {"layer": "AST validator", "what": "sqlglot parses the SQL: one statement, read-only node types, allow-listed "
                                       "tables, no email/phone columns, allow-listed functions."},
    {"layer": "Least-privilege role", "what": f"Runs as {ANALYST_ROLE}: SELECT-only, with a column-level grant "
                                              "that hides email and phone."},
    {"layer": "Read-only sandbox", "what": f"READ ONLY transaction, {STATEMENT_TIMEOUT} statement timeout, "
                                           f"{MAX_ROWS}-row cap, always rolled back."},
    {"layer": "Rate limit + audit", "what": "12 questions per minute per client; every question and every block "
                                            "is logged."},
    {"layer": "Safe output", "what": "Results are escaped in the browser; the summariser is told rows are data."},
]


class HistoryItem(BaseModel):
    question: str = Field(..., max_length=MAX_QUESTION_CHARS)
    sql: str = Field(..., max_length=4000)


class AskRequest(BaseModel):
    question: str = Field(..., max_length=2000, examples=["Which companies made the most offers?"])
    history: list[HistoryItem] = Field(default_factory=list, max_length=4)


def build_router(connect: Callable) -> APIRouter:
    router = APIRouter(prefix="/api/ask", tags=["ask (text-to-SQL)"])
    service = AskService(connect)
    limiter = RateLimiter()

    @router.get("/config")
    def config():
        cfg = llm.resolve_config()
        return {"provider": cfg.label, "mode": "offline" if cfg.provider == "offline" else "llm",
                "suggestions": SUGGESTED_QUESTIONS, "red_team": RED_TEAM_PROMPTS,
                "verified_examples": EXAMPLE_COUNT, "security_layers": SECURITY_LAYERS,
                "max_question_chars": MAX_QUESTION_CHARS}

    @router.post("")
    def ask(req: AskRequest, request: Request):
        client = hashlib.sha256((request.client.host if request.client else "?").encode()).hexdigest()[:12]
        allowed, retry_after = limiter.allow(client)
        if not allowed:
            raise HTTPException(429, f"Too many questions. Try again in {retry_after} s.",
                                headers={"Retry-After": str(retry_after)})
        return service.ask(req.question, [h.model_dump() for h in req.history])

    @router.get("/audit")
    def audit():
        return list(service.audit)

    router.service = service  # exposed for tests
    return router
