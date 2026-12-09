from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from broker.api import create_app
from broker.config import Settings
from broker.simulation import Simulation

JOB = {"team": "vision", "gpus": 2, "estimated_minutes": 60, "priority": "normal"}
MINUTES = 60


@pytest.fixture
def client(sim) -> TestClient:
    return TestClient(create_app(sim))


def advance(client: TestClient, minutes: int) -> None:
    assert client.post("/clock/advance", json={"seconds": minutes * MINUTES}).status_code == 200


def test_submit_then_get(client):
    created = client.post("/jobs", json=JOB)

    assert created.status_code == 201
    job = created.json()
    assert job == {
        "id": 1, "team": "vision", "gpus": 2, "estimated_minutes": 60, "priority": "normal",
        "status": "queued", "node_id": None, "submitted_at": "1970-01-01T00:00:00Z",
        "started_at": None, "finished_at": None, "interruptions": 0,
    }  # fmt: skip
    assert client.get("/jobs/1").json() == job


def test_idempotency_key_makes_a_retry_return_the_same_job(client):
    first = client.post("/jobs", json=JOB, headers={"Idempotency-Key": "k1"})
    retry = client.post("/jobs", json=JOB, headers={"Idempotency-Key": "k1"})

    assert (first.status_code, retry.status_code) == (201, 200)
    assert retry.json()["id"] == first.json()["id"]
    assert client.get("/jobs").json()["total"] == 1


def test_idempotency_key_reused_for_a_different_job_is_a_conflict(client):
    client.post("/jobs", json=JOB, headers={"Idempotency-Key": "k1"})
    clash = client.post("/jobs", json={**JOB, "gpus": 8}, headers={"Idempotency-Key": "k1"})

    assert clash.status_code == 409
    assert "k1" in clash.json()["detail"]


@pytest.mark.parametrize(
    "change",
    [
        {"gpus": 3},
        {"gpus": 16},
        {"estimated_minutes": 0},
        {"priority": "urgent"},
        {"team": ""},
        {"team": "Vision Team"},
    ],
)
def test_invalid_submission_is_a_422_with_an_explanation(client, change):
    response = client.post("/jobs", json={**JOB, **change})

    assert response.status_code == 422
    assert response.json()["detail"]
    assert client.get("/jobs").json()["total"] == 0


def test_unknown_job_is_a_404(client):
    assert client.get("/jobs/42").status_code == 404
    assert client.post("/jobs/42/cancel").status_code == 404


def test_job_runs_and_finishes_as_the_clock_moves(client):
    client.post("/jobs", json=JOB)

    advance(client, 5)
    running = client.get("/jobs/1").json()
    assert running["status"] == "running" and running["started_at"] == "1970-01-01T00:05:00Z"
    [node] = client.get("/nodes").json()
    assert (node["type"], node["team"], node["status"], node["used_gpus"]) == ("gpu-m", "vision", "ready", 2)
    assert running["node_id"] == node["id"]

    advance(client, 60)
    assert client.get("/jobs/1").json()["status"] == "succeeded"
    assert client.get("/clock").json() == {"now": "1970-01-01T01:05:00Z"}


def test_cancel_queued_running_and_finished(client):
    client.post("/jobs", json=JOB)
    assert client.post("/jobs/1/cancel").json()["status"] == "cancelled"
    assert client.post("/jobs/1/cancel").status_code == 200  # repeating is harmless

    client.post("/jobs", json=JOB)
    advance(client, 5)
    assert client.post("/jobs/2/cancel").json()["status"] == "cancelled"

    client.post("/jobs", json=JOB)
    advance(client, 120)
    assert client.get("/jobs/3").json()["status"] == "succeeded"
    assert client.post("/jobs/3/cancel").status_code == 409


def test_completion_reported_by_a_call(client):
    client.post("/jobs", json=JOB)
    assert client.post("/jobs/1/complete", json={"outcome": "failed"}).status_code == 409  # still queued

    advance(client, 5)
    done = client.post("/jobs/1/complete", json={"outcome": "failed"})
    assert done.status_code == 200 and done.json()["status"] == "failed"
    assert client.post("/jobs/1/complete", json={"outcome": "cancelled"}).status_code == 422


def test_listing_filters_pages_and_orders(client):
    for team in ["vision", "nlp", "vision", "speech", "vision"]:
        client.post("/jobs", json={**JOB, "team": team})
    client.post("/jobs/1/cancel")

    queue = client.get("/jobs", params={"status": "queued"}).json()
    assert queue["total"] == 4 and [job["id"] for job in queue["items"]] == [2, 3, 4, 5]

    page = client.get("/jobs", params={"team": "vision", "limit": 2, "offset": 1, "order": "newest"}).json()
    assert page["total"] == 3 and [job["id"] for job in page["items"]] == [3, 1]

    both = client.get("/jobs", params={"status": ["queued", "cancelled"]}).json()
    assert both["total"] == 5
    assert client.get("/jobs", params={"limit": 0}).status_code == 422


def test_nodes_can_include_the_ones_already_given_back(client):
    client.post("/jobs", json=JOB)
    advance(client, 600)

    assert client.get("/nodes").json() == []
    [gone] = client.get("/nodes", params={"include_terminated": True}).json()
    assert (gone["status"], gone["end_reason"]) == ("terminated", "idle")


def test_cost_report_per_team_and_for_a_window(client):
    client.post("/jobs", json=JOB)  # 2 GPUs for an hour on a gpu-m: see tests/test_costs.py
    client.post("/jobs", json={**JOB, "team": "nlp", "gpus": 1})
    advance(client, 600)

    report = client.get("/costs").json()
    assert [team["team"] for team in report["teams"]] == ["nlp", "vision"]
    vision = report["teams"][1]
    assert vision == {
        "team": "vision",
        "gpu_hours": 2.0,
        "usage_cost": 2.25,
        "idle_cost": 3.375,
        "total_cost": 5.625,
    }
    assert report["total"]["total_cost"] == pytest.approx(5.625 + 1.25)
    assert (report["from"], report["to"]) == (None, None)

    window = {"from": "1970-01-01T00:35:00Z", "to": "1970-01-01T01:05:00Z"}
    half_hour = client.get("/costs", params=window).json()
    assert half_hour["teams"][1]["gpu_hours"] == 1.0
    assert half_hour["teams"][1]["total_cost"] == 2.25


def test_interruptible_nodes_and_interrupted_jobs_are_visible(calm):
    sim = Simulation(":memory:", replace(calm, interruptible_priorities=("low",)))
    client = TestClient(create_app(sim))
    client.post("/jobs", json={**JOB, "priority": "low"})
    sim.conn.execute("UPDATE provider_nodes SET reclaim_at = ?", (30 * MINUTES,))

    [node] = client.get("/nodes").json()
    assert (node["interruptible"], node["price_per_hour"], node["draining"]) == (True, 1.575, False)
    advance(client, 28)
    assert client.get("/nodes").json()[0]["draining"] is True

    advance(client, 2)
    job = client.get("/jobs/1").json()
    assert (job["status"], job["interruptions"], job["node_id"]) == ("queued", 1, None)
    [replacement] = client.get("/nodes").json()
    assert replacement["interruptible"] is False


def test_stats_show_queue_depth_longest_wait_and_provider_trouble(client, sim, monkeypatch):
    monkeypatch.setattr(sim.provider, "_in_outage", lambda node_type, interruptible, now: True)
    client.post("/jobs", json=JOB)
    advance(client, 2)

    stats = client.get("/stats").json()
    assert stats["jobs"] == {"queued": 1, "running": 0, "succeeded": 0, "failed": 0, "cancelled": 0}
    assert stats["longest_wait_seconds"] == 120
    assert stats["max_nodes"] == 10
    assert stats["launch_backoff"] == {"gpu-m": "1970-01-01T00:03:00Z"}
    assert client.get("/healthz").json() == {"status": "ok"}


def test_metrics_are_served_in_prometheus_text_format(client):
    client.post("/jobs", json=JOB)
    client.post("/jobs", json={**JOB, "team": "nlp", "gpus": 8})
    advance(client, 5)

    response = client.get("/metrics")
    assert response.headers["content-type"].startswith("text/plain")
    lines = response.text.splitlines()
    for expected in [
        'broker_jobs{status="running"} 2',
        'broker_jobs{status="queued"} 0',
        "broker_longest_wait_seconds 0",
        'broker_nodes{status="ready"} 2',
        "broker_node_limit 10",
        'broker_gpus{state="busy"} 10',
        'broker_gpus{state="total"} 12',
        "broker_launch_backoff 0",
        "broker_billed_dollars 2.1667",  # two nodes owe their ten-minute minimum: (4.50 + 8.50) / 6
    ]:
        assert expected in lines


def test_page_and_api_can_be_served_by_one_process(sim, tmp_path):
    (tmp_path / "index.html").write_text("<title>GPU Job Broker</title>")
    client = TestClient(create_app(sim, ui_dir=str(tmp_path)))

    assert "GPU Job Broker" in client.get("/").text
    assert client.post("/api/jobs", json=JOB).status_code == 201
    assert client.get("/api/stats").json()["jobs"]["queued"] == 1
    assert client.get("/api/docs").status_code == 200


def test_state_survives_a_restart_of_the_service(tmp_path):
    path = str(tmp_path / "broker.db")
    first = Simulation(path, Settings())
    with TestClient(create_app(first)) as client:
        client.post("/jobs", json=JOB, headers={"Idempotency-Key": "k1"})
        advance(client, 30)
        before = (client.get("/jobs").json(), client.get("/nodes").json(), client.get("/clock").json())
    first.close()

    with TestClient(create_app(Simulation(path, Settings()))) as client:
        assert (
            client.get("/jobs").json(),
            client.get("/nodes").json(),
            client.get("/clock").json(),
        ) == before
        assert client.post("/jobs", json=JOB, headers={"Idempotency-Key": "k1"}).status_code == 200
