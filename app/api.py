import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, StrictBool

from app.agent import diagnose
from app.deploy import Store, deployment_status, resolve
from app.models import Logs, Settings
from app.providers import provider


def auth(key: Annotated[str, Depends(APIKeyHeader(name="X-Agent-Key"))]):
    expected = os.getenv("AGENT_KEY")
    if not expected or not secrets.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(403, "Invalid local key")


@asynccontextmanager
async def lifespan(app):
    app.state.settings = Settings.model_validate_json(
        Path(os.getenv("AGENT_CONFIG", "config.json")).read_text()
    )
    app.state.store = Store(os.getenv("AGENT_DB", "agent.db"))
    with httpx.Client(timeout=15) as client:
        app.state.client = client
        yield


app = FastAPI(
    title="Brandon DevOps Agent", lifespan=lifespan, dependencies=[Depends(auth)]
)


def ci(project: str):
    p = app.state.settings.projects.get(project)
    if not p:
        raise HTTPException(404, "Unknown project")
    return provider(p, app.state.client)


@app.get("/projects")
def projects():
    return {
        k: {
            "repo": p.repo,
            "platform": p.platform,
            "targets": app.state.settings.targets.get(k, []),
        }
        for k, p in app.state.settings.projects.items()
    }


@app.get("/{project}/branches")
def branches(project: str):
    return ci(project).list_branches()


@app.get("/{project}/runs")
def runs(project: str, ref: str | None = None):
    return ci(project).list_runs(ref)


@app.get("/{project}/runs/{run_id}")
def details(project: str, run_id: int):
    c = ci(project)
    return {"run": c.get_run(run_id), "jobs": c.list_jobs(run_id)}


@app.get("/{project}/runs/{run_id}/jobs/{job_id}/logs")
def logs(project: str, run_id: int, job_id: int):
    c = ci(project)
    c.get_run(run_id)
    j = next((j for j in c.list_jobs(run_id) if j.id == job_id), None)
    if not j:
        raise HTTPException(404, "Unknown job")
    if j.status in ("running", "queued"):
        return Logs(state="waiting")
    return c.get_job_logs(job_id)


@app.get("/{project}/runs/{run_id}/diagnosis")
def diagnosis(project: str, run_id: int):
    return diagnose(ci(project), run_id)


class Target(BaseModel):
    ref: str
    environment: str


class Confirmation(BaseModel):
    confirm: StrictBool
    sha: str


@app.post("/{project}/deployments/preview")
def preview(project: str, target: Target):
    return app.state.store.preview(
        resolve(
            app.state.settings, ci(project), project, target.ref, target.environment
        )
    )


@app.post("/deployments/{key}/confirm")
def confirm(key: str, body: Confirmation):
    if not body.confirm:
        raise HTTPException(403, "Explicit confirmation required")
    store = app.state.store
    return store.confirm(
        key, body.sha, ci(store.load(key)["plan"].project), app.state.settings
    )


@app.get("/deployments/{key}")
def status(key: str):
    store = app.state.store
    return deployment_status(store, key, ci(store.load(key)["plan"].project))
