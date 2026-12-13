"""Conductor over the local API: plan first, your go second, and the $2 rule (D-009)."""

import json
import time

import pytest
from fakes import FakeClient, message
from fastapi.testclient import TestClient

from ezra import core
from ezra.api import create_app
from ezra.conductor.runner import JobOutcome
from ezra.config import load_limits, load_routing
from ezra.gateway import Gateway
from ezra.pricing import load_pricing
from ezra.store import Store

H = {"X-Ezra-Client": "test"}
STEP = {"step_id": "a", "brief": "write it", "depends_on": [], "department": "code_joe",
        "tools": [], "finish_test": "tests pass", "budget_usd": 0.5}


@pytest.fixture
def client(tmp_path):
    def open_gateway(store):
        reply = message(json.dumps({"steps": [STEP]}), model="claude-opus-5-5")
        return Gateway(store=store, routing=load_routing(), limits=load_limits(),
                       pricing=load_pricing(), client=FakeClient([reply]))
    app = create_app(open_store=lambda: Store(tmp_path / "ezra.db"), open_gateway=open_gateway,
                     poll_seconds=0.01)
    return TestClient(app)


def test_plan_endpoint_returns_steps_and_spend_and_runs_nothing(client):
    r = client.post("/api/conductor/jobs", json={"goal": "build a thing"}, headers=H)
    assert r.status_code == 201
    job = r.json()
    assert job["status"] == "planned" and [s["step_id"] for s in job["steps"]] == ["a"]
    assert job["spent_usd"] > 0 and all(s["status"] == "pending" for s in job["steps"])
    got = client.get(f"/api/conductor/jobs/{job['job_id']}").json()
    assert got["steps"] == job["steps"] and got["running"] is False


def test_budget_over_the_task_cap_needs_your_yes(client):
    over = load_limits().task_budget_usd + 1
    r = client.post("/api/conductor/jobs", json={"goal": "g", "budget_usd": over}, headers=H)
    assert r.status_code == 409 and "needs your yes" in r.json()["detail"]
    ok = client.post("/api/conductor/jobs",
                     json={"goal": "g", "budget_usd": over, "confirmed_over_cap": True},
                     headers=H)
    assert ok.status_code == 201


def test_budget_above_the_daily_cap_is_refused_even_when_confirmed(client):
    r = client.post("/api/conductor/jobs", headers=H, json={
        "goal": "g", "budget_usd": load_limits().daily_budget_usd + 1,
        "confirmed_over_cap": True})
    assert r.status_code == 400


def test_unknown_job_is_404(client):
    assert client.get("/api/conductor/jobs/job_nope").status_code == 404
    assert client.post("/api/conductor/jobs/job_nope/start", headers=H).status_code == 404


def test_start_runs_in_the_background_and_a_second_start_is_refused(client, monkeypatch):
    job = client.post("/api/conductor/jobs", json={"goal": "g"}, headers=H).json()
    seen = []

    def fake_resume(store, gw, job_id, **kw):
        seen.append(job_id)
        time.sleep(0.3)
        return JobOutcome(job_id, "done", 0.2, None)
    monkeypatch.setattr(core, "resume_saved_job", fake_resume)
    r = client.post(f"/api/conductor/jobs/{job['job_id']}/start", headers=H)
    assert r.status_code == 202
    assert client.post(f"/api/conductor/jobs/{job['job_id']}/start", headers=H).status_code == 409
    assert client.get(f"/api/conductor/jobs/{job['job_id']}").json()["running"] is True
    for _ in range(100):
        if not client.get(f"/api/conductor/jobs/{job['job_id']}").json()["running"]:
            break
        time.sleep(0.05)
    assert seen == [job["job_id"]]
