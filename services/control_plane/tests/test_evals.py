"""Eval datasets and runs (M6b): import, run, worker through the gateway, resume, report."""

import asyncio
import statistics
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import orjson
import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from tomato_common.api_keys import ApiKeySigner, ApiKeyVerifier
from tomato_common.projection import CatalogConfig
from tomato_common.streams import ConsumerOptions
from tomato_control.eval_scoring import wilson_interval
from tomato_control.eval_worker import EvalWorker
from tomato_control.evals import EVAL_STREAM, EvalService
from tomato_control.main import create_app
from tomato_control.models import EvalResult
from tomato_control.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration

SEED = Path(__file__).resolve().parents[3] / "infra" / "seed" / "evals"
ADMIN_TOKEN = "e" * 40
AUTH = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
SMALL, OTHER = "openai/gpt-4.1-mini", "anthropic/claude-haiku-5-5"
SCORER = {"type": "json_fields_match", "fields": ["decision", "amount_inr"]}
FAST = ConsumerOptions(batch_size=8, block_ms=10, claim_idle_ms=0, retry_backoff_base_s=0.001)
USAGE = {"prompt_tokens": 120, "completion_tokens": 12}


def _policy(variables: dict[str, Any], full: bool) -> dict[str, Any]:
    """v1 approves what is left; v2 also applies the window and escalation rules."""
    left = max(variables["order_total_inr"] - variables["already_refunded_inr"], 0)
    amount = min(variables["requested_inr"], left)
    if amount == 0:
        return {"decision": "deny", "amount_inr": 0}
    if full and variables["hours_since_delivery"] > 48:
        return {"decision": "deny", "amount_inr": 0}
    if full and amount > 1000:
        return {"decision": "escalate", "amount_inr": amount}
    return {"decision": "approve", "amount_inr": amount}


class FakeGateway:
    """Answers like the gateway would, and records each call's headers and body."""

    def __init__(self, verifier: ApiKeyVerifier) -> None:
        self.verifier = verifier
        self.callers: set[tuple[str, str]] = set()
        self.calls: list[httpx.Request] = []
        self.busy_left = 0
        self.serve_instead: str | None = None
        self.crash = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.crash:
            raise RuntimeError("worker died mid-batch")
        self.calls.append(request)
        claims = self.verifier.verify(request.headers["Authorization"].removeprefix("Bearer "))
        self.callers.add((claims.team_id, claims.key_id))
        if self.busy_left:
            self.busy_left -= 1
            body = {"error": {"code": "rate_limit_exceeded", "message": "slow down"}}
            return httpx.Response(429, json=body)
        payload = orjson.loads(request.content)
        version = request.headers["X-Tomato-Prompt"].rsplit("@v", 1)[1]
        answer = _policy(payload["tomato_variables"], full=version == "2")
        provider, model = (self.serve_instead or payload["model"]).split("/", 1)
        completion = {
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": orjson.dumps(answer).decode()},
                }
            ],
            "usage": USAGE,
        }
        headers = {
            "X-Tomato-Provider": provider,
            "X-Tomato-Model": model,
            "X-Tomato-Trace-Id": str(uuid.uuid4()),
        }
        return httpx.Response(200, json=completion, headers=headers)


@pytest.fixture
async def admin(
    settings: ControlPlaneSettings,
    engine: AsyncEngine,
    redis: Redis,
    seed_catalog: Callable[[], Awaitable[CatalogConfig]],
) -> AsyncIterator[httpx.AsyncClient]:
    await seed_catalog()
    app = create_app(settings.model_copy(update={"admin_token": SecretStr(ADMIN_TOKEN)}))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://control") as http:
            yield http


@pytest.fixture
async def team_id(admin: httpx.AsyncClient, signing_keys: tuple[str, str]) -> uuid.UUID:
    key = (await admin.post("/api/eval/team", json={})).json()["api_key"]
    claims = ApiKeyVerifier({"k1": signing_keys[1]}, "tomato-control-plane").verify(key)
    return uuid.UUID(claims.team_id)


@pytest.fixture
async def prompt_id(admin: httpx.AsyncClient, team_id: uuid.UUID) -> str:
    created = await admin.post(
        f"/api/v1/teams/{team_id}/prompts", json={"name": "refund-decision"}, headers=AUTH
    )
    prompt = created.json()["id"]
    for version in ("v1", "v2"):
        body = (SEED / f"refund-decision.{version}.json").read_bytes()
        added = await admin.post(
            f"/api/v1/prompts/{prompt}/versions",
            content=body,
            headers={**AUTH, "Content-Type": "application/json"},
        )
        assert added.status_code == 201, added.text
    return str(prompt)


async def _import(
    admin: httpx.AsyncClient, team_id: uuid.UUID, body: bytes, name: str = "refund-cases"
) -> httpx.Response:
    return await admin.post(
        f"/api/v1/teams/{team_id}/datasets?name={name}",
        content=body,
        headers={**AUTH, "Content-Type": "application/x-ndjson"},
    )


@pytest.fixture
async def dataset_id(admin: httpx.AsyncClient, team_id: uuid.UUID) -> str:
    response = await _import(admin, team_id, (SEED / "refund-cases.jsonl").read_bytes())
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _create_run(
    admin: httpx.AsyncClient, dataset: str, prompt: str, **overrides: Any
) -> httpx.Response:
    body = {
        "dataset_id": dataset,
        "prompt_id": prompt,
        "versions": [1, 2],
        "deployments": [SMALL, OTHER],
        "scorer": SCORER,
        **overrides,
    }
    return await admin.post("/api/v1/eval-runs", json=body, headers=AUTH)


@pytest.fixture
def fake_gateway(signing_keys: tuple[str, str]) -> FakeGateway:
    return FakeGateway(ApiKeyVerifier({"k1": signing_keys[1]}, "tomato-control-plane"))


@pytest.fixture
def make_worker(
    engine: AsyncEngine, redis: Redis, fake_gateway: FakeGateway, signing_keys: tuple[str, str]
) -> Callable[..., Awaitable[EvalWorker]]:
    async def make(name: str = "w1", options: ConsumerOptions = FAST) -> EvalWorker:
        gateway = httpx.AsyncClient(
            transport=httpx.MockTransport(fake_gateway.handle), base_url="http://gateway"
        )
        worker = EvalWorker(
            redis,
            async_sessionmaker(engine, expire_on_commit=False),
            gateway,
            signer=ApiKeySigner(signing_keys[0], key_id="k1", issuer="tomato-control-plane"),
            key_lifetime=timedelta(minutes=15),
            consumer=name,
            options=options,
            concurrency=4,
        )
        await worker.create_group()
        return worker

    return make


async def _drain(*workers: EvalWorker) -> None:
    """Process until no worker finds anything left."""
    while sum(await asyncio.gather(*(w.process_next_batch() for w in workers))):
        pass


async def _results(engine: AsyncEngine, run_id: str) -> list[EvalResult]:
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        found = await session.scalars(
            select(EvalResult).where(EvalResult.run_id == uuid.UUID(run_id))
        )
        return list(found)


# Datasets


async def test_dataset_is_imported_in_one_batch(
    admin: httpx.AsyncClient, team_id: uuid.UUID, dataset_id: str
) -> None:
    listed = (await admin.get(f"/api/v1/teams/{team_id}/datasets", headers=AUTH)).json()

    assert [(d["id"], d["name"], d["items"]) for d in listed["datasets"]] == [
        (dataset_id, "refund-cases", 30)
    ]


async def test_bad_line_names_itself_and_nothing_is_stored(
    admin: httpx.AsyncClient, team_id: uuid.UUID
) -> None:
    good = b'{"variables": {"a": 1}, "expected": "x"}'
    bad_files = {
        b"\n".join([good, good, b'{"variables": "not an object"}']): "Line 3: variables",
        b"\n".join([good, b"", good, b"{broken"]): "Line 4 is not valid JSON",
        b"\n".join([good, good, b'{"variables": {}, "surprise": 1}']): "Line 3: surprise",
        b"\n\n": "no items",
    }
    for body, message in bad_files.items():
        response = await _import(admin, team_id, body)
        assert response.status_code == 422, body
        assert response.json()["error"]["code"] == "invalid_dataset"
        assert message in response.json()["error"]["message"]

    listed = (await admin.get(f"/api/v1/teams/{team_id}/datasets", headers=AUTH)).json()
    assert listed["datasets"] == []


async def test_dataset_names_are_unique_per_team(
    admin: httpx.AsyncClient, team_id: uuid.UUID, dataset_id: str
) -> None:
    again = await _import(admin, team_id, b'{"variables": {}}')

    assert (again.status_code, again.json()["error"]["code"]) == (409, "dataset_exists")


# Runs


async def test_runs_that_cannot_work_are_refused(
    admin: httpx.AsyncClient, team_id: uuid.UUID, dataset_id: str, prompt_id: str
) -> None:
    other = await _import(admin, team_id, b'{"variables": {"order_id": "TMT-1"}}', "other")
    cases = [
        ({"deployments": ["nope/model"]}, "Unknown deployments"),
        ({"versions": [1, 7]}, "no versions [7]"),
        ({"scorer": {"type": "llm_judge"}}, "Invalid scorer"),
        ({"dataset_id": other.json()["id"]}, "Item 1 does not fit version 1"),
    ]
    for overrides, message in cases:
        response = await _create_run(admin, dataset_id, prompt_id, **overrides)
        assert response.status_code == 422, overrides
        assert message in response.json()["error"]["message"]


async def test_run_through_the_gateway_reports_per_variant(
    admin: httpx.AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    fake_gateway: FakeGateway,
    make_worker: Callable[..., Awaitable[EvalWorker]],
    team_id: uuid.UUID,
    dataset_id: str,
    prompt_id: str,
) -> None:
    created = await _create_run(admin, dataset_id, prompt_id)
    run = created.json()
    assert (created.status_code, run["status"], run["enqueued"]) == (201, "queued", 120)
    assert run["expected_results"] == 120

    await _drain(await make_worker())

    report = (await admin.get(f"/api/v1/eval-runs/{run['id']}", headers=AUTH)).json()
    assert (report["status"], report["completed_results"]) == ("done", 120)
    assert report["finished_at"] is not None
    stored = await _results(engine, run["id"])
    assert len(stored) == 120
    by_variant = {v["variant_id"]: v for v in report["variants"]}
    for variant in report["variants"]:
        own = [r for r in stored if str(r.variant_id) == variant["variant_id"]]
        passes = sum(r.score for r in own)
        latencies = sorted(r.latency_ms for r in own)
        assert variant["results"] == len(own) == 30
        assert variant["passes"] == passes
        assert variant["accuracy"] == pytest.approx(passes / 30)
        low, high = wilson_interval(int(passes), 30)
        assert (variant["accuracy_low"], variant["accuracy_high"]) == pytest.approx((low, high))
        assert variant["p50_latency_ms"] == pytest.approx(statistics.median(latencies))
        p95 = statistics.quantiles(latencies, n=100, method="inclusive")[94]
        assert variant["p95_latency_ms"] == pytest.approx(p95)
        assert variant["cost_micro_inr"] == sum(r.cost_micro_inr for r in own) > 0
        assert variant["cost_per_item_micro_inr"] == -(-variant["cost_micro_inr"] // 30)
        assert variant["error_rate"] == 0
    accuracy = {
        (v["prompt_version"], v["deployment_id"]): v["accuracy"] for v in by_variant.values()
    }
    # v1 misses the 6 expired and 6 high-value cases; v2 states the whole policy.
    assert accuracy == {(1, OTHER): 0.6, (1, SMALL): 0.6, (2, OTHER): 1.0, (2, SMALL): 1.0}

    # Every call went through the gateway the way a team calls it.
    call = fake_gateway.calls[0]
    assert call.url.path == "/v1/chat/completions"
    # As the run's own team, with the run's short-lived key.
    assert fake_gateway.callers == {(str(team_id), f"eval-{run['id']}")}
    assert call.headers["X-Tomato-Cache-Control"] == "no-cache"
    assert call.headers["X-Tomato-Session-Id"] == f"eval-{run['id']}"
    assert {c.headers["X-Tomato-Prompt"] for c in fake_gateway.calls} == {
        "refund-decision@v1",
        "refund-decision@v2",
    }
    assert {orjson.loads(c.content)["model"] for c in fake_gateway.calls} == {SMALL, OTHER}

    items = (await admin.get(f"/api/v1/eval-runs/{run['id']}/items?limit=20", headers=AUTH)).json()
    rest = (
        await admin.get(
            f"/api/v1/eval-runs/{run['id']}/items?limit=20&page=2",
            headers=AUTH,
        )
    ).json()
    assert len(items["items"]) == 20 and len(rest["items"]) == 10 and rest["total"] == 30
    assert all(len(item["results"]) == 4 for item in items["items"] + rest["items"])

    # Promoting the winner is the audited label move.
    best = max(report["variants"], key=lambda v: v["accuracy"])["prompt_version"]
    promoted = await admin.put(
        f"/api/v1/prompts/{prompt_id}/labels/production", json={"version": best}, headers=AUTH
    )
    audit = (await admin.get("/api/v1/audit?limit=1", headers=AUTH)).json()["entries"][0]
    assert promoted.json()["labels"] == {"production": 2}
    assert (audit["action"], audit["details"]["to_version"]) == ("prompt.label.set", 2)


async def test_run_list_has_numbered_pages_newest_first(
    admin: httpx.AsyncClient, team_id: uuid.UUID, dataset_id: str, prompt_id: str
) -> None:
    created = [(await _create_run(admin, dataset_id, prompt_id)).json()["id"] for _ in range(3)]

    pages = [
        (
            await admin.get(
                f"/api/v1/teams/{team_id}/eval-runs?limit=2&page={number}", headers=AUTH
            )
        ).json()
        for number in (1, 2)
    ]

    assert [run["id"] for page in pages for run in page["runs"]] == created[::-1]
    assert [page["total"] for page in pages] == [3, 3]


async def test_job_delivered_twice_gives_one_result_and_one_call(
    admin: httpx.AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    fake_gateway: FakeGateway,
    make_worker: Callable[..., Awaitable[EvalWorker]],
    dataset_id: str,
    prompt_id: str,
) -> None:
    run = (
        await _create_run(admin, dataset_id, prompt_id, versions=[2], deployments=[SMALL])
    ).json()
    first = (await redis.xrange(EVAL_STREAM, count=1))[0][1]
    await redis.xadd(EVAL_STREAM, first)

    await _drain(await make_worker())

    assert len(await _results(engine, run["id"])) == 30
    assert len(fake_gateway.calls) == 30


async def test_worker_dies_mid_run_then_resume_finishes_without_duplicates(
    admin: httpx.AsyncClient,
    engine: AsyncEngine,
    fake_gateway: FakeGateway,
    make_worker: Callable[..., Awaitable[EvalWorker]],
    dataset_id: str,
    prompt_id: str,
) -> None:
    run = (await _create_run(admin, dataset_id, prompt_id)).json()
    first = await make_worker("first")
    await first.process_next_batch()
    await first.process_next_batch()
    fake_gateway.crash = True
    await first.process_next_batch()  # read, never acknowledged: the worker "died" here
    fake_gateway.crash = False
    stored_before = len(await _results(engine, run["id"]))

    resumed = (await admin.post(f"/api/v1/eval-runs/{run['id']}/resume", headers=AUTH)).json()
    await _drain(await make_worker("second"))

    assert stored_before == 16
    assert resumed["enqueued"] == 120 - 16
    report = (await admin.get(f"/api/v1/eval-runs/{run['id']}", headers=AUTH)).json()
    assert (report["status"], report["completed_results"]) == ("done", 120)
    assert len(await _results(engine, run["id"])) == 120
    done_resume = (await admin.post(f"/api/v1/eval-runs/{run['id']}/resume", headers=AUTH)).json()
    assert done_resume["enqueued"] == 0


async def test_run_is_marked_done_exactly_once_by_racing_workers(
    admin: httpx.AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    make_worker: Callable[..., Awaitable[EvalWorker]],
    dataset_id: str,
    prompt_id: str,
) -> None:
    run = (
        await _create_run(admin, dataset_id, prompt_id, versions=[1], deployments=[SMALL])
    ).json()
    one_at_a_time = FAST.model_copy(update={"batch_size": 1})
    workers = [await make_worker(f"w{n}", one_at_a_time) for n in range(4)]

    await _drain(*workers)
    finished = (await admin.get(f"/api/v1/eval-runs/{run['id']}", headers=AUTH)).json()[
        "finished_at"
    ]
    job = (await redis.xrange(EVAL_STREAM, count=1))[0][1]
    await redis.xadd(EVAL_STREAM, job)
    await _drain(workers[0])
    again = (await admin.get(f"/api/v1/eval-runs/{run['id']}", headers=AUTH)).json()

    assert finished is not None
    assert (again["status"], again["finished_at"]) == ("done", finished)


async def test_busy_gateway_is_retried_not_scored(
    admin: httpx.AsyncClient,
    engine: AsyncEngine,
    fake_gateway: FakeGateway,
    make_worker: Callable[..., Awaitable[EvalWorker]],
    dataset_id: str,
    prompt_id: str,
) -> None:
    run = (
        await _create_run(admin, dataset_id, prompt_id, versions=[2], deployments=[SMALL])
    ).json()
    fake_gateway.busy_left = 3

    await _drain(await make_worker())

    stored = await _results(engine, run["id"])
    assert len(stored) == 30
    assert all(r.error is None and r.score == 1.0 for r in stored)


async def test_answer_from_another_model_counts_as_an_error(
    admin: httpx.AsyncClient,
    engine: AsyncEngine,
    fake_gateway: FakeGateway,
    make_worker: Callable[..., Awaitable[EvalWorker]],
    dataset_id: str,
    prompt_id: str,
) -> None:
    run = (
        await _create_run(admin, dataset_id, prompt_id, versions=[2], deployments=[SMALL])
    ).json()
    fake_gateway.serve_instead = OTHER

    await _drain(await make_worker())

    report = (await admin.get(f"/api/v1/eval-runs/{run['id']}", headers=AUTH)).json()
    variant = report["variants"][0]
    assert (variant["accuracy"], variant["error_rate"]) == (0.0, 1.0)
    assert variant["p50_latency_ms"] is None
    assert {r.error for r in await _results(engine, run["id"])} == {f"served by {OTHER}"}


async def test_lost_enqueue_leaves_the_run_queued_until_resumed(
    admin: httpx.AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    dataset_id: str,
    prompt_id: str,
) -> None:
    from tomato_control.evals import NewEvalRun

    sessions = async_sessionmaker(engine, expire_on_commit=False)
    unreachable = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    request = NewEvalRun.model_validate(
        {
            "dataset_id": dataset_id,
            "prompt_id": prompt_id,
            "versions": [1],
            "deployments": [SMALL],
            "scorer": SCORER,
        }
    )
    try:
        run, enqueued = await EvalService(sessions, unreachable).create_run("admin", request)
    finally:
        await unreachable.aclose()

    resumed = (await admin.post(f"/api/v1/eval-runs/{run.id}/resume", headers=AUTH)).json()

    assert (run.status, enqueued) == ("queued", 0)
    assert resumed["enqueued"] == 30
    assert await redis.xlen(EVAL_STREAM) == 30
    async with engine.connect() as connection:
        actions = (
            (await connection.execute(text("SELECT action FROM audit_log ORDER BY id")))
            .scalars()
            .all()
        )
    assert actions[-2:] == ["eval_run.create", "eval_run.resume"]
