"""The agent loop: the model, through the gateway, with the order tools.

The service holds no state between turns: each turn reads the session's history from the
database, runs, and writes its messages back in one insert, so any replica can serve the next
turn of any session.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import orjson
import structlog
from openai import APIError, APIStatusError, AsyncOpenAI
from sqlalchemy import func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_common.ids import new_id
from tomato_refund_agent.models import AgentMessage, AgentSession, Customer
from tomato_refund_agent.tools import TOOL_SPECS, EscalateToHuman, OrderTools

logger = structlog.get_logger(__name__)

SESSION_HEADER = "X-Tomato-Session-Id"
TRACE_HEADER = "X-Tomato-Trace-Id"
HANDOFF_REPLY = (
    "I have passed your request to a support colleague, who will get back to you shortly."
)
FAILURE_REPLY = "Sorry, I could not finish that just now. Please try again in a moment."


class CustomerNotFoundError(LookupError):
    pass


class SessionNotFoundError(LookupError):
    pass


class TurnConflictError(Exception):
    """Another turn of the same session was stored first."""


class AgentLLMError(Exception):
    def __init__(self, message: str, trace_ids: list[str]) -> None:
        super().__init__(message)
        self.trace_ids = trace_ids


@dataclass(frozen=True, slots=True)
class ToolStep:
    tool: str
    arguments: dict[str, Any]
    result: dict[str, Any]


@dataclass(slots=True)
class TurnResult:
    reply: str
    steps: list[ToolStep] = field(default_factory=list)
    trace_ids: list[str] = field(default_factory=list)
    escalated: bool = False


@dataclass(frozen=True, slots=True)
class LoopSettings:
    model: str
    max_tool_steps: int


class Agent:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        llm: AsyncOpenAI,
        settings: LoopSettings,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._llm = llm
        self._settings = settings
        self._clock = clock

    async def start(self, customer_id: str) -> uuid.UUID:
        async with self._sessions() as session, session.begin():
            if await session.get(Customer, customer_id) is None:
                raise CustomerNotFoundError(f"Customer '{customer_id}' does not exist.")
            chat = AgentSession(id=new_id(), customer_id=customer_id)
            session.add(chat)
        return chat.id

    async def history(self, session_id: uuid.UUID) -> list[AgentMessage]:
        async with self._sessions() as session:
            if await session.get(AgentSession, session_id) is None:
                raise SessionNotFoundError(f"Session '{session_id}' does not exist.")
            rows = await session.scalars(
                select(AgentMessage)
                .where(AgentMessage.session_id == session_id)
                .order_by(AgentMessage.turn, AgentMessage.seq)
            )
            return list(rows)

    async def turn(self, session_id: uuid.UUID, text: str) -> TurnResult:
        async with self._sessions() as session:
            found = (
                await session.execute(
                    select(AgentSession, Customer.name)
                    .join(Customer, Customer.id == AgentSession.customer_id)
                    .where(AgentSession.id == session_id)
                )
            ).first()
            if found is None:
                raise SessionNotFoundError(f"Session '{session_id}' does not exist.")
            chat, customer_name = found
            past = await session.scalars(
                select(AgentMessage.message)
                .where(AgentMessage.session_id == session_id)
                .order_by(AgentMessage.turn, AgentMessage.seq)
            )
            history = list(past)
            turn_number = 1 + (
                await session.scalar(
                    select(func.coalesce(func.max(AgentMessage.turn), 0)).where(
                        AgentMessage.session_id == session_id
                    )
                )
                or 0
            )
        tools = OrderTools(
            self._sessions, customer_id=chat.customer_id, session_id=chat.id, clock=self._clock
        )
        new: list[tuple[dict[str, Any], str | None]] = [({"role": "user", "content": text}, None)]
        result = TurnResult(reply="")
        try:
            await self._run(chat.id, customer_name, history, new, tools, result)
        except APIError as exc:
            if isinstance(exc, APIStatusError) and (
                failed := exc.response.headers.get(TRACE_HEADER)
            ):
                result.trace_ids.append(failed)
            new.append(({"role": "assistant", "content": FAILURE_REPLY}, None))
            await self._save(chat.id, turn_number, new)
            logger.warning("agent_llm_failed", session_id=str(chat.id), error=str(exc))
            raise AgentLLMError(_describe(exc), result.trace_ids) from exc
        await self._save(chat.id, turn_number, new)
        return result

    async def _run(
        self,
        session_id: uuid.UUID,
        customer_name: str,
        history: list[dict[str, Any]],
        new: list[tuple[dict[str, Any], str | None]],
        tools: OrderTools,
        result: TurnResult,
    ) -> None:
        for round_number in range(self._settings.max_tool_steps + 1):
            message, trace_id = await self._complete(
                session_id, customer_name, [*history, *(m for m, _ in new)]
            )
            if trace_id:
                result.trace_ids.append(trace_id)
            tool_calls = message.get("tool_calls") or []
            if not tool_calls:
                new.append((message, trace_id))
                result.reply = message.get("content") or ""
                return
            if round_number == self._settings.max_tool_steps:
                # Out of steps: a person takes over. The unanswered tool calls are not kept,
                # so the stored history stays a valid conversation.
                summary = f"The agent stopped after {self._settings.max_tool_steps} tool steps."
                handoff = await tools.escalate_to_human(EscalateToHuman(summary=summary))
                result.steps.append(ToolStep("escalate_to_human", {"summary": summary}, handoff))
                result.escalated = True
                result.reply = HANDOFF_REPLY
                new.append(({"role": "assistant", "content": HANDOFF_REPLY}, trace_id))
                return
            new.append((message, trace_id))
            for call in tool_calls:
                name, arguments = call["function"]["name"], call["function"]["arguments"]
                outcome = await tools.call(name, arguments)
                result.steps.append(ToolStep(name, _loads(arguments), outcome))
                if name == "escalate_to_human" and "error" not in outcome:
                    result.escalated = True
                content = orjson.dumps(outcome).decode()
                new.append(({"role": "tool", "tool_call_id": call["id"], "content": content}, None))

    async def _complete(
        self, session_id: uuid.UUID, customer_name: str, messages: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], str | None]:
        raw = await self._llm.chat.completions.with_raw_response.create(
            model=self._settings.model,
            messages=messages,  # type: ignore[arg-type]
            tools=TOOL_SPECS,  # type: ignore[arg-type]
            temperature=0,
            extra_headers={SESSION_HEADER: str(session_id)},
            extra_body={"tomato_variables": {"customer_name": customer_name}},
        )
        completion = raw.parse()
        reply = completion.choices[0].message
        message: dict[str, Any] = {"role": "assistant", "content": reply.content}
        if reply.tool_calls:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.function.name, "arguments": call.function.arguments},
                    # Provider extras, such as the signature Gemini wants back.
                    **(call.model_extra or {}),
                }
                for call in reply.tool_calls
                if call.type == "function"
            ]
        return message, raw.headers.get(TRACE_HEADER)

    async def _save(
        self,
        session_id: uuid.UUID,
        turn_number: int,
        messages: list[tuple[dict[str, Any], str | None]],
    ) -> None:
        rows = [
            {
                "session_id": session_id,
                "turn": turn_number,
                "seq": seq,
                "message": message,
                "trace_id": trace_id,
            }
            for seq, (message, trace_id) in enumerate(messages)
        ]
        try:
            async with self._sessions() as session, session.begin():
                await session.execute(insert(AgentMessage), rows)
        except IntegrityError as exc:
            raise TurnConflictError(
                "Another message of this session was answered at the same time; send it again."
            ) from exc


def _loads(arguments: str) -> dict[str, Any]:
    try:
        value = orjson.loads(arguments or "{}")
    except orjson.JSONDecodeError:
        return {"raw": arguments}
    return value if isinstance(value, dict) else {"raw": value}


def _describe(exc: APIError) -> str:
    if isinstance(exc, APIStatusError):
        return f"the gateway answered {exc.status_code}"
    return "the gateway could not be reached"
