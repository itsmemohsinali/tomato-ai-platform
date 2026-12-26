"""HTTP API of the refund agent: start a chat for a customer, then send messages to it."""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from openai import AsyncOpenAI
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_common.logging import configure_logging
from tomato_refund_agent.agent import (
    Agent,
    AgentLLMError,
    CustomerNotFoundError,
    LoopSettings,
    SessionNotFoundError,
    TurnConflictError,
)
from tomato_refund_agent.db import create_engine
from tomato_refund_agent.models import Customer
from tomato_refund_agent.settings import AgentSettings

# Domain errors and the HTTP status and code each maps to.
_ERROR_STATUS: dict[type[Exception], tuple[int, str]] = {
    CustomerNotFoundError: (404, "customer_not_found"),
    SessionNotFoundError: (404, "session_not_found"),
    TurnConflictError: (409, "turn_conflict"),
    AgentLLMError: (502, "llm_unavailable"),
}


class NewSession(BaseModel):
    customer_id: str = Field(min_length=1, max_length=16)


class SessionCreated(BaseModel):
    session_id: uuid.UUID


class UserMessage(BaseModel):
    text: str = Field(min_length=1, max_length=2_000)


class StepView(BaseModel):
    tool: str
    arguments: dict[str, Any]
    result: dict[str, Any]


class TurnView(BaseModel):
    reply: str
    steps: list[StepView]
    # Gateway traces of this turn's LLM calls, in order.
    trace_ids: list[str]
    escalated: bool


class MessageView(BaseModel):
    turn: int
    role: str
    content: str | None
    tool_calls: list[dict[str, Any]] | None = None
    trace_id: str | None


class History(BaseModel):
    session_id: uuid.UUID
    messages: list[MessageView]


class CustomerView(BaseModel):
    id: str
    name: str
    city: str


class Customers(BaseModel):
    customers: list[CustomerView]


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: AgentSettings = app.state.settings
    engine = create_engine(settings.database_url)
    llm = AsyncOpenAI(
        base_url=f"{settings.gateway_url.rstrip('/')}/v1",
        api_key=settings.api_key.get_secret_value(),
        default_headers={"X-Tomato-Route": settings.route, "X-Tomato-Prompt": settings.prompt},
        timeout=settings.call_timeout_s,
        # The gateway already retries and falls back across providers.
        max_retries=0,
    )
    app.state.engine = engine
    app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
    app.state.agent = Agent(
        app.state.sessions,
        llm,
        LoopSettings(model=settings.model, max_tool_steps=settings.max_tool_steps),
    )
    try:
        yield
    finally:
        await llm.close()
        await engine.dispose()


def _agent(request: Request) -> Agent:
    agent: Agent = request.app.state.agent
    return agent


AgentDep = Annotated[Agent, Depends(_agent)]


async def _domain_error(_request: Request, exc: Exception) -> JSONResponse:
    status, code = next(m for t, m in _ERROR_STATUS.items() if isinstance(exc, t))
    body: dict[str, Any] = {"error": {"code": code, "message": str(exc), "param": None}}
    if isinstance(exc, AgentLLMError):
        body["error"]["trace_ids"] = exc.trace_ids
    return JSONResponse(body, status_code=status)


async def _validation_error(_request: Request, exc: Exception) -> JSONResponse:
    errors = exc.errors() if isinstance(exc, RequestValidationError) else []
    first = errors[0] if errors else {"loc": (), "msg": "Invalid request."}
    location = ".".join(str(part) for part in first["loc"] if part != "body")
    message = f"{location}: {first['msg']}" if location else str(first["msg"])
    body = {"error": {"code": "invalid_request", "message": message, "param": location or None}}
    return JSONResponse(body, status_code=422)


async def _no_store(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    response = await call_next(request)
    # Replies carry order and refund details of one customer.
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def create_app(settings: AgentSettings | None = None) -> FastAPI:
    settings = settings or AgentSettings()
    if not settings.api_key.get_secret_value():
        raise ValueError("TOMATO_AGENT_API_KEY (the refund-agent team's key) is required")
    configure_logging(settings.log_level, json_output=settings.log_json)
    app = FastAPI(title="Tomato refund agent", lifespan=_lifespan)
    app.state.settings = settings
    app.middleware("http")(_no_store)
    for error_type in _ERROR_STATUS:
        app.add_exception_handler(error_type, _domain_error)
    app.add_exception_handler(RequestValidationError, _validation_error)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/agent/customers")
    async def customers(request: Request) -> Customers:
        """The demo customers, for the chat page's picker."""
        sessions: async_sessionmaker[AsyncSession] = request.app.state.sessions
        async with sessions() as session:
            rows = await session.scalars(select(Customer).order_by(Customer.id))
            return Customers(
                customers=[CustomerView(id=c.id, name=c.name, city=c.city) for c in rows]
            )

    @app.post("/agent/sessions", status_code=201)
    async def start(body: NewSession, agent: AgentDep) -> SessionCreated:
        return SessionCreated(session_id=await agent.start(body.customer_id))

    @app.post("/agent/sessions/{session_id}/messages")
    async def message(session_id: uuid.UUID, body: UserMessage, agent: AgentDep) -> TurnView:
        result = await agent.turn(session_id, body.text)
        return TurnView(
            reply=result.reply,
            steps=[
                StepView(tool=s.tool, arguments=s.arguments, result=s.result) for s in result.steps
            ],
            trace_ids=result.trace_ids,
            escalated=result.escalated,
        )

    @app.get("/agent/sessions/{session_id}")
    async def history(session_id: uuid.UUID, agent: AgentDep) -> History:
        rows = await agent.history(session_id)
        return History(
            session_id=session_id,
            messages=[
                MessageView(
                    turn=row.turn,
                    role=row.message["role"],
                    content=row.message.get("content"),
                    tool_calls=row.message.get("tool_calls"),
                    trace_id=row.trace_id,
                )
                for row in rows
            ],
        )

    return app
