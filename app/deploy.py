import getpass
import json
import secrets
import sqlite3
import time
from contextlib import closing

from fastapi import HTTPException

from app.agent import diagnose
from app.models import Plan


def resolve(settings, ci, project, ref, environment):
    if environment not in settings.targets.get(project, []):
        raise HTTPException(403, "Environment denied")
    p = settings.projects[project]
    branch = next((b for b in ci.list_branches() if b.name == ref), None)
    if not branch:
        raise HTTPException(404, "Branch unavailable")
    run = next(
        (
            r
            for r in ci.list_runs(ref)
            if r.ref == ref and r.source == "push" and r.sha == branch.sha
        ),
        None,
    )
    if not run or run.status != "success":
        raise HTTPException(409, "Successful push required at branch head")
    jobs = ci.list_jobs(run.id)
    for name in ("build", "test"):
        if [j.status for j in jobs if j.name == name] != ["success"]:
            raise HTTPException(409, "Both build and test must pass")
    job_id = None
    if p.platform == "gitlab":
        manual = [
            j.id
            for j in jobs
            if j.name == "deploy-test" and j.raw == "manual" and j.stage == "deploy"
        ]
        if len(manual) != 1:
            raise HTTPException(409, "Manual job unavailable")
        job_id = manual[0]
    return Plan(
        project=project,
        branch=branch,
        run_id=run.id,
        job_id=job_id,
        repo=p.repo,
        workflow=p.workflow,
        environment=environment,
        instance=str(p.base or p.platform),
        default=p.default,
    )


class Store:
    def __init__(self, path):
        self.path = path
        with closing(self.connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS approvals(
            id TEXT PRIMARY KEY, plan TEXT UNIQUE, created INTEGER, operator TEXT,
            approved INTEGER, state TEXT, result TEXT, updated INTEGER)""")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    def preview(self, plan):
        now = int(time.time())
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT OR IGNORE INTO approvals VALUES(?,?,?,NULL,NULL,'pending',NULL,?)",
                (secrets.token_urlsafe(24), plan.model_dump_json(), now, now),
            )
            row = db.execute(
                "SELECT * FROM approvals WHERE plan=?", (plan.model_dump_json(),)
            ).fetchone()
            if row["state"] != "pending":
                raise HTTPException(409, "Already submitted")
            if row["created"] + 600 <= now:
                db.execute(
                    "UPDATE approvals SET id=?,created=?,updated=? WHERE id=?",
                    (secrets.token_urlsafe(24), now, now, row["id"]),
                )
                row = db.execute(
                    "SELECT * FROM approvals WHERE plan=?", (plan.model_dump_json(),)
                ).fetchone()
            db.commit()
        return {"approval": row["id"], "expires": row["created"] + 600, "plan": plan}

    def load(self, key):
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM approvals WHERE id=?", (key,)).fetchone()
        if not row:
            raise HTTPException(404, "Unknown approval")
        return dict(row) | {
            "plan": Plan.model_validate_json(row["plan"]),
            "result": json.loads(row["result"] or "null"),
        }

    def save(self, key, state, result):
        with closing(self.connect()) as db:
            db.execute(
                "UPDATE approvals SET state=?,result=?,updated=unixepoch() WHERE id=?",
                (state, json.dumps(result), key),
            )

    def confirm(self, key, sha, ci, settings):
        row = self.load(key)
        a = row["plan"]
        if row["state"] != "pending" or sha != a.branch.sha:
            raise HTTPException(409, "Approval mismatch or already used")
        if a != resolve(settings, ci, a.project, a.branch.name, a.environment):
            raise HTTPException(409, "Target changed")
        with closing(self.connect()) as db:
            changed = db.execute(
                """UPDATE approvals SET state='submitting',operator=?,approved=unixepoch(),updated=unixepoch()
                WHERE id=? AND state='pending' AND created>unixepoch()-600""",
                (getpass.getuser(), key),
            )
            if changed.rowcount != 1:
                raise HTTPException(409, "Expired or already submitted")
        try:
            result = ci.trigger_deploy(a)
        except HTTPException as exc:
            self.save(
                key,
                "unknown" if exc.status_code >= 500 else "rejected",
                {"error": exc.status_code},
            )
            raise
        except (KeyError, TypeError, ValueError, AttributeError):
            self.save(key, "unknown", {})
            raise HTTPException(
                502, "Uncertain submission. Check CI before any further action"
            ) from None
        self.save(key, "submitted", result)
        return self.load(key)

    def refresh(self, key, ci):
        row = self.load(key)
        if row["state"] != "submitted":
            return row
        result = row["result"]
        run = ci.get_run(result["run_id"])
        jobs = ci.list_jobs(run.id)
        deploy = next(
            (
                j
                for j in jobs
                if j.name == "deploy-test"
                and (not result.get("job_id") or result["job_id"] == j.id)
            ),
            None,
        )
        status = run.status
        if deploy and deploy.raw == "manual":
            status = "queued"
        elif deploy and (status == "success" or deploy.status == "failed"):
            status = deploy.status
        elif status == "success":
            status = "unknown"
        if status in ("success", "failed", "cancelled", "skipped"):
            self.save(key, status, result)
        return self.load(key) | {"current": status}


def deployment_status(store, key, ci):
    row = store.refresh(key, ci)
    if row["state"] == "failed":
        row["diagnosis"] = diagnose(ci, row["result"]["run_id"])
    return row
