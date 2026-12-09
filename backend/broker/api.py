"""HTTP API for the broker.

    uvicorn --factory broker.api:create_app

Environment: BROKER_DB names the SQLite file (default broker.db), BROKER_IDLE_MINUTES
overrides the idle timeout, and BROKER_UI_DIR points at a built copy of the page to serve
alongside the API. Interactive documentation is served at /docs.
"""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .broker import IdempotencyConflict, InvalidJob, InvalidTransition, JobNotFound
from .config import MINUTE, Settings
from .costs import TeamCost, cost_report
from .models import Job, Node
from .simulation import Simulation

Priority = Literal["high", "normal", "low"]
JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]


class JobIn(BaseModel):
    team: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$", examples=["vision"])
    gpus: int = Field(description="1, 2, 4 or 8", examples=[4])
    estimated_minutes: int = Field(gt=0, le=30 * 24 * 60, examples=[90])
    priority: Priority = "normal"


class JobOut(BaseModel):
    id: int
    team: str
    gpus: int
    estimated_minutes: int
    priority: Priority
    status: JobStatus
    node_id: str | None
    submitted_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    interruptions: int = Field(description="times the job lost its node and went back to the queue")


class JobPage(BaseModel):
    items: list[JobOut]
    total: int = Field(description="how many jobs match the filter, not just this page")


class CompletionIn(BaseModel):
    outcome: Literal["succeeded", "failed"]


class NodeOut(BaseModel):
    id: str
    type: str
    team: str
    gpus: int
    used_gpus: int
    price_per_hour: float
    interruptible: bool
    status: Literal["launching", "ready", "terminated"]
    draining: bool = Field(description="the provider is about to take the node back")
    launched_at: datetime
    ready_at: datetime | None
    idle_since: datetime | None
    terminated_at: datetime | None
    end_reason: str | None


class TeamCostOut(BaseModel):
    team: str
    gpu_hours: float
    usage_cost: float
    idle_cost: float
    total_cost: float


class CostReportOut(BaseModel):
    start: datetime | None = Field(serialization_alias="from")
    end: datetime | None = Field(serialization_alias="to")
    teams: list[TeamCostOut]
    total: TeamCostOut


class ClockOut(BaseModel):
    now: datetime


class AdvanceIn(BaseModel):
    seconds: int = Field(gt=0, le=14 * 24 * 3600)


class StatsOut(BaseModel):
    now: datetime
    max_nodes: int
    jobs: dict[JobStatus, int]
    longest_wait_seconds: int = Field(description="how long the oldest queued job has been waiting")
    launch_backoff: dict[str, datetime] = Field(
        description="node types the provider refused, and when we retry"
    )


def _time(seconds: int | None) -> datetime | None:
    return None if seconds is None else datetime.fromtimestamp(seconds, timezone.utc)


def _seconds(moment: datetime | None) -> int | None:
    if moment is None:
        return None
    if moment.tzinfo is None:  # the API speaks UTC
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


def _job(job: Job) -> JobOut:
    return JobOut(
        id=job.id,
        team=job.team,
        gpus=job.gpus,
        estimated_minutes=job.estimated_seconds // MINUTE,
        priority=job.priority,
        status=job.status,
        node_id=job.node_id,
        submitted_at=_time(job.submitted_at),
        started_at=_time(job.started_at),
        finished_at=_time(job.finished_at),
        interruptions=job.interruptions,
    )


def _node(node: Node) -> NodeOut:
    return NodeOut(
        id=node.id,
        type=node.type,
        team=node.team,
        gpus=node.gpus,
        used_gpus=node.used_gpus,
        price_per_hour=node.price_per_hour,
        interruptible=bool(node.interruptible),
        status=node.status,
        draining=bool(node.draining),
        launched_at=_time(node.launched_at),
        ready_at=_time(node.ready_at),
        idle_since=_time(node.idle_since),
        terminated_at=_time(node.terminated_at),
        end_reason=node.end_reason,
    )


def _cost(cost: TeamCost) -> TeamCostOut:
    return TeamCostOut(
        team=cost.team,
        gpu_hours=round(cost.gpu_hours, 4),
        usage_cost=round(cost.usage_cost, 4),
        idle_cost=round(cost.idle_cost, 4),
        total_cost=round(cost.total_cost, 4),
    )


def _settings_from_env() -> Settings:
    settings = Settings()
    if minutes := os.environ.get("BROKER_IDLE_MINUTES"):
        settings = replace(settings, idle_timeout=int(minutes) * MINUTE)
    return settings


def create_app(sim: Simulation | None = None, ui_dir: str | None = None) -> FastAPI:
    if sim is None:
        sim = Simulation(os.environ.get("BROKER_DB", "broker.db"), _settings_from_env())
        ui_dir = os.environ.get("BROKER_UI_DIR")

    app = FastAPI(title="Shared GPU Job Broker", version="1.0")

    def fail(code: int):
        def handler(_: Request, error: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(error)}, status_code=code)

        return handler

    app.add_exception_handler(JobNotFound, fail(404))
    app.add_exception_handler(InvalidJob, fail(422))
    app.add_exception_handler(IdempotencyConflict, fail(409))
    app.add_exception_handler(InvalidTransition, fail(409))

    @app.post("/jobs", response_model=JobOut, status_code=201, tags=["jobs"])
    def submit_job(
        body: JobIn,
        response: Response,
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=200)] = None,
    ) -> JobOut:
        """Queue a job. Send an `Idempotency-Key` header to make a retry safe: the same key
        from the same team returns the original job with 200 instead of creating another."""
        with sim.transaction():
            job, created = sim.broker.submit(
                body.team, body.gpus, body.estimated_minutes * MINUTE, body.priority, idempotency_key
            )
        if not created:
            response.status_code = 200
        return _job(job)

    @app.get("/jobs", response_model=JobPage, tags=["jobs"])
    def list_jobs(
        status: Annotated[list[JobStatus] | None, Query(description="repeat to match several")] = None,
        team: str | None = None,
        order: Literal["oldest", "newest"] = "oldest",
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> JobPage:
        """Jobs by submission time. `status=queued` is the queue."""
        with sim.transaction():
            jobs, total = sim.broker.list_jobs(status or (), team, order == "newest", limit, offset)
        return JobPage(items=[_job(job) for job in jobs], total=total)

    @app.get("/jobs/{job_id}", response_model=JobOut, tags=["jobs"])
    def get_job(job_id: int) -> JobOut:
        with sim.transaction():
            return _job(sim.broker.get_job(job_id))

    @app.post("/jobs/{job_id}/cancel", response_model=JobOut, tags=["jobs"])
    def cancel_job(job_id: int) -> JobOut:
        """Cancel a queued or running job. Repeating the call is harmless."""
        with sim.transaction():
            return _job(sim.broker.cancel(job_id))

    @app.post("/jobs/{job_id}/complete", response_model=JobOut, tags=["jobs"])
    def complete_job(job_id: int, body: CompletionIn) -> JobOut:
        """Report that a running job has ended. Without this call the simulated clock ends
        the job as succeeded once its estimated duration has passed."""
        with sim.transaction():
            return _job(sim.broker.complete(job_id, body.outcome))

    @app.get("/nodes", response_model=list[NodeOut], tags=["nodes"])
    def list_nodes(include_terminated: bool = False) -> list[NodeOut]:
        with sim.transaction():
            return [_node(node) for node in sim.broker.list_nodes(include_terminated)]

    @app.get("/costs", response_model=CostReportOut, tags=["costs"])
    def costs(
        start: Annotated[datetime | None, Query(alias="from")] = None,
        end: Annotated[datetime | None, Query(alias="to")] = None,
    ) -> CostReportOut:
        """GPU-hours and cost per team for the window [from, to). A node's whole bill goes to
        the team it was launched for; `idle_cost` is the part no job was using."""
        with sim.transaction():
            teams = cost_report(sim.conn, sim.settings, sim.clock.now(), _seconds(start), _seconds(end))
        total = TeamCost(
            "all",
            sum(t.gpu_hours for t in teams),
            sum(t.usage_cost for t in teams),
            sum(t.idle_cost for t in teams),
        )
        return CostReportOut(start=start, end=end, teams=[_cost(t) for t in teams], total=_cost(total))

    @app.get("/stats", response_model=StatsOut, tags=["operations"])
    def stats() -> StatsOut:
        with sim.transaction():
            numbers = sim.broker.stats()
            now = sim.clock.now()
        return StatsOut(
            now=_time(now),
            max_nodes=sim.settings.max_nodes,
            jobs=numbers["jobs"],
            longest_wait_seconds=numbers["longest_wait_seconds"],
            launch_backoff={name: _time(at) for name, at in numbers["launch_backoff"].items()},
        )

    @app.get("/metrics", response_class=PlainTextResponse, tags=["operations"])
    def metrics() -> str:
        """The numbers worth an alert, in the Prometheus text format."""
        with sim.transaction():
            numbers = sim.broker.stats()
            nodes = sim.broker.list_nodes()
            billed = sim.provider.invoice()
        lines = ["# TYPE broker_jobs gauge"]
        lines += [f'broker_jobs{{status="{name}"}} {count}' for name, count in numbers["jobs"].items()]
        lines += [
            "# TYPE broker_longest_wait_seconds gauge",
            f"broker_longest_wait_seconds {numbers['longest_wait_seconds']}",
            "# TYPE broker_nodes gauge",
            f'broker_nodes{{status="launching"}} {sum(node.status == "launching" for node in nodes)}',
            f'broker_nodes{{status="ready"}} {sum(node.status == "ready" for node in nodes)}',
            "# TYPE broker_node_limit gauge",
            f"broker_node_limit {sim.settings.max_nodes}",
            "# TYPE broker_gpus gauge",
            f'broker_gpus{{state="busy"}} {sum(node.used_gpus for node in nodes)}',
            f'broker_gpus{{state="total"}} {sum(node.gpus for node in nodes)}',
            "# TYPE broker_launch_backoff gauge",
            f"broker_launch_backoff {len(numbers['launch_backoff'])}",
            "# TYPE broker_billed_dollars counter",
            f"broker_billed_dollars {billed:.4f}",
        ]
        return "\n".join(lines) + "\n"

    @app.get("/clock", response_model=ClockOut, tags=["simulation"])
    def read_clock() -> ClockOut:
        with sim.transaction():
            return ClockOut(now=_time(sim.clock.now()))

    @app.post("/clock/advance", response_model=ClockOut, tags=["simulation"])
    def advance_clock(body: AdvanceIn) -> ClockOut:
        """Move simulated time forward. Time never passes on its own in this service."""
        with sim.transaction():
            sim.advance(body.seconds)
            return ClockOut(now=_time(sim.clock.now()))

    @app.get("/healthz", tags=["operations"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    if ui_dir is None:
        return app

    # One process for both: the page at /, and the API under /api, where the page looks for it.
    site = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    site.mount("/api", app)
    site.mount("/", StaticFiles(directory=ui_dir, html=True))
    return site
