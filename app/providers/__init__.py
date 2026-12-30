import os
import re
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from app.models import Branch, CIProvider, Job, Logs, Run


def normalize(s):
    return {
        "created": "queued",
        "pending": "queued",
        "waiting": "queued",
        "preparing": "queued",
        "requested": "queued",
        "in_progress": "running",
        "failure": "failed",
        "timed_out": "failed",
        "startup_failure": "failed",
        "canceled": "cancelled",
        "manual": "skipped",
    }.get(
        s,
        s
        if s in ("queued", "running", "success", "failed", "cancelled", "skipped")
        else "unknown",
    )


def redact(text):
    for key, value in os.environ.items():
        if value and re.search("TOKEN|KEY|SECRET|PASSWORD", key, re.IGNORECASE):
            text = text.replace(value, "[redacted]")
    text = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", text)
    text = re.sub(
        r"(?im)^.*(?:authorization|password|secret|token|api[_-]?key|bearer |private key|://[^/ ]+@).*$",
        "[redacted]",
        text,
    )
    return re.sub(r"(?:gh[pousr]_|github_pat_|glpat-|sk-)[\w-]+", "[redacted]", text)


class Base:
    def __init__(self, p, client):
        self.p = p
        self.client = client

    def request(self, path, body=None, logs=False, **params):
        token = os.getenv(self.p.read if body is None else self.p.write)
        public = (
            body is None and self.p.platform == "github" and self.p.read == "PUBLIC"
        )
        if not public and (
            not token or (body is not None and token == os.getenv(self.p.read))
        ):
            raise HTTPException(503, "Missing or non-separated CI credentials")
        headers = (
            {}
            if public
            else {"Authorization": "Bearer " + token}
            if self.p.platform == "github"
            else {"PRIVATE-TOKEN": token}
        )
        try:
            r = self.client.request(
                "GET" if body is None else "POST",
                self.root + path,
                params=params,
                headers=headers,
                json=body,
                follow_redirects=False,
            )
            if logs and r.status_code == 302 and self.p.platform == "github":
                url = httpx.URL(r.headers.get("location", ""))
                if url.scheme != "https" or not url.host.endswith(
                    (".blob.core.windows.net", ".actions.githubusercontent.com")
                ):
                    return Logs(state="unavailable")
                r = self.client.get(url, follow_redirects=False)
            if logs and r.status_code in (202, 404, 410):
                return Logs(state="waiting" if r.status_code == 202 else "unavailable")
            if (
                r.status_code == 429
                or r.status_code == 403
                and (
                    r.headers.get("x-ratelimit-remaining") == "0"
                    or "retry-after" in r.headers
                )
            ):
                raise HTTPException(429, "CI rate limited")
            if not r.is_success:
                raise HTTPException(
                    r.status_code
                    if r.status_code in (401, 403, 404, 409, 422)
                    else 502,
                    "CI request rejected",
                )
            if logs:
                data = redact(r.text)
                for ref in (self.p.read, self.p.write):
                    if secret := os.getenv(ref):
                        data = data.replace(secret, "[redacted]")
                data = data[-60000:]
                return Logs(
                    state="available" if data.strip() else "unavailable", text=data
                )
            return r.json() if r.content else {}
        except httpx.TimeoutException:
            raise HTTPException(504, "CI timeout") from None
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502, "CI transport or response error") from None

    def pages(self, path, key=None, limit=10, **params):
        for page in range(1, limit + 1):
            result = self.request(path, page=page, per_page=100, **params)
            rows = result[key] if key else result
            yield from rows
            if len(rows) < 100:
                break

    def check(self, r):
        if r.workflow != self.p.workflow:
            raise HTTPException(403, "Workflow not allowed")
        return r


class GitHubProvider(Base):
    @property
    def root(self):
        return "https://api.github.com/repos/" + self.p.repo

    def list_branches(self):
        return [
            Branch(name=b["name"], sha=b["commit"]["sha"])
            for b in self.pages("/branches")
        ]

    def status(self, x):
        raw = x.get("conclusion") or x["status"]
        return {
            "id": x["id"],
            "url": x["html_url"],
            "raw": raw,
            "status": normalize(raw),
        }

    def run(self, x):
        return self.check(
            Run(
                **self.status(x),
                sha=x["head_sha"],
                ref=x["head_branch"] or "",
                workflow=x["path"].removeprefix(".github/workflows/"),
                source=x["event"],
            )
        )

    def list_runs(self, ref=None):
        return [
            self.run(x)
            for x in self.pages(
                "/actions/workflows/ci.yml/runs",
                "workflow_runs",
                1,
                **({"branch": ref} if ref else {}),
            )
        ]

    def get_run(self, run_id):
        return self.run(self.request(f"/actions/runs/{run_id}"))

    def list_jobs(self, run_id):
        return [
            Job(**self.status(x), name=x["name"], stage=x["name"].split("-")[0])
            for x in self.pages(f"/actions/runs/{run_id}/jobs", "jobs")
        ]

    def get_job_logs(self, job_id):
        return self.request(f"/actions/jobs/{job_id}/logs", logs=True)

    def trigger_deploy(self, approved_request):
        a = approved_request
        result = self.request(
            "/actions/workflows/ci.yml/dispatches",
            {
                "ref": a.default,
                "inputs": {"release_sha": a.branch.sha, "environment": a.environment},
                "return_run_details": True,
            },
        )
        if not result.get("workflow_run_id"):
            raise HTTPException(502, "Dispatch outcome unknown")
        return {"run_id": result["workflow_run_id"], "url": result["html_url"]}


class GitLabProvider(Base):
    @property
    def root(self):
        return (
            str(self.p.base).rstrip("/")
            + "/api/v4/projects/"
            + quote(self.p.repo, safe="")
        )

    def list_branches(self):
        return [
            Branch(name=x["name"], sha=x["commit"]["id"])
            for x in self.pages("/repository/branches")
        ]

    def status(self, x):
        return {
            "id": x["id"],
            "url": x["web_url"],
            "raw": x["status"],
            "status": normalize(x["status"]),
        }

    def run(self, x):
        return Run(
            **self.status(x),
            ref=x["ref"],
            sha=x["sha"],
            workflow=self.p.workflow,
            source=x.get("source", "unknown"),
        )

    def list_runs(self, ref=None):
        return [
            self.run(x)
            for x in self.pages("/pipelines", limit=1, **({"ref": ref} if ref else {}))
        ]

    def get_run(self, run_id):
        return self.run(self.request(f"/pipelines/{run_id}"))

    def list_jobs(self, run_id):
        return [
            Job(**self.status(x), name=x["name"], stage=x["stage"])
            for x in self.pages(f"/pipelines/{run_id}/jobs")
        ]

    def get_job_logs(self, job_id):
        return self.request(f"/jobs/{job_id}/trace", logs=True)

    def trigger_deploy(self, approved_request):
        a = approved_request
        job = self.request(f"/jobs/{a.job_id}/play", {})
        return {"run_id": a.run_id, "url": job["web_url"], "job_id": job["id"]}


def provider(p, client) -> CIProvider:
    return (GitHubProvider if p.platform == "github" else GitLabProvider)(p, client)
