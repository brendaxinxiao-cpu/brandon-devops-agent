# Brandon DevOps Agent V1

[简体中文](README.zh-CN.md)

A local FastAPI assistant for native GitHub Actions and GitLab CI pipelines. Pushes run build and test independently of the agent. A human can approve an isolated test deployment. No production credentials or infrastructure are needed.

```mermaid
flowchart LR
  Push --> CI[Actions or GitLab CI]
  User --> API[FastAPI /docs]
  API --> Graph[LangGraph inspect → collect → report]
  Graph --> Read[CIProvider reads]
  Read --> CI
  Graph -. optional evidence selection .-> Model[OpenAI]
  API --> Plan[Preview and explicit SHA confirmation]
  Plan --> DB[(SQLite audit)]
  Plan --> Gate[Recheck push, jobs and SHA]
  Gate --> Native[Workflow dispatch or manual job]
  Native --> CI
```

## Start locally

Use Python 3.12. Run from the repository root.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp config.example.json config.json
export AGENT_KEY="$(python -c 'import secrets;print(secrets.token_urlsafe(32))')"
# Set GH_READ_TOKEN via a secret manager or hidden shell input.
read -rsp 'GitHub read-only token: ' GH_READ_TOKEN && export GH_READ_TOKEN
python -m uvicorn app.api:app --host 127.0.0.1 --port 8000 --no-access-log
```

Open http://127.0.0.1:8000/docs and choose **Authorize** with the local AGENT_KEY. Keep the key available in your own terminal or password manager. Alternatively use curl in a shell with the same key. Only use loopback on a trusted single-user machine. The key grants all configured agent operations. The audit actor is the local server account.

```bash
curl -H "X-Agent-Key: $AGENT_KEY" http://127.0.0.1:8000/brandon/runs?ref=main
```

## Configuration and permissions

- AGENT_CONFIG defaults to config.json. Project aliases map to allowlisted repositories. The separate targets map grants deployment to test only. Remove an entry to disable deployments. Protect this file and the SQLite file (AGENT_DB, default agent.db).
- GitHub uses owner/repo and ci.yml. Use a repository-scoped read token with Actions and Contents read. For public metadata only, set read to PUBLIC for anonymous access. Logs can require authentication. For deployment provide a distinct GH_DEPLOY_TOKEN with Actions write before startup. Never place token values in JSON, CI scripts, command arguments or Git.
- For GitLab add a project entry such as the following and optionally add its alias to targets. Use separate project access tokens with read_api for reads and api with job play rights for deployment. Configure a trusted isolated runner and the standard .gitlab-ci.yml path. GitLab live acceptance is pending.
```json
"lab": {"platform":"gitlab","base":"https://gitlab.example.org","repo":"group/repo","workflow":".gitlab-ci.yml","read":"GL_READ_TOKEN","write":"GL_DEPLOY_TOKEN"}
```
- Only connect trusted sandbox repositories. Protect workflow definitions and the default branch. CI runs repository code. Do not attach production secrets, privileged runners or production network access. Platform users with direct dispatch rights can bypass the local approval UI. Restrict those rights on the provider.
- Optional OPENAI_API_KEY enables model-assisted selection of the root error from up to 12 redacted candidate lines (400 characters each) per failed job. DIAG_MODEL defaults to gpt-4.1-mini. Enable only if those excerpts may be sent to OpenAI. The model can return only an evidence index. Local rules map that evidence and stage to a cause and suggested fix. Invalid responses or outages fall back to local rules. No shell or action tool is exposed to the graph. Redaction is best effort. Keep secrets out of CI output and disable HTTP debug logging and external tracing.

## API and controlled deployment

All endpoints require X-Agent-Key. The CIProvider contract and normalized models live in app/models.py. Providers return raw status alongside queued, running, success, failed, cancelled, skipped or unknown. A manual GitLab job retains raw manual.

| Method | Path | Result or body |
|---|---|---|
| GET | /projects | Configured repositories and targets |
| GET | /{project}/branches | Branches and full SHAs |
| GET | /{project}/runs?ref=main | Latest 100 runs, optional ref |
| GET | /{project}/runs/{id} | Run and jobs |
| GET | /{project}/runs/{id}/jobs/{job}/logs | Redacted tail up to 60,000 characters, waiting or unavailable |
| GET | /{project}/runs/{id}/diagnosis | Run, stages, findings with exact evidence and confidence, or 不足以诊断 |
| POST | /{project}/deployments/preview | {"ref":"main","environment":"test"} |
| POST | /deployments/{approval}/confirm | {"confirm":true,"sha":"full SHA from preview"} |
| GET | /deployments/{approval} | Audit, run link and refreshed status. Failed deployments include diagnosis |

Review the repository, workflow, SHA, operation and target before confirming within ten minutes. A successful push for the branch head with passing build and test jobs is required twice. A SQLite conditional update consumes each plan once before the POST. Branch and job listings scan at most 1,000 entries. Missing prerequisites block dispatch.

GitHub dispatches the configured default workflow using return_run_details and pins build and test checkout to release_sha. The platform run SHA identifies the workflow ref. The approval records the target SHA separately. GitLab plays the existing pipeline's deploy-test job. The smoke deployment serves a release marker on an ephemeral loopback port, verifies its SHA over HTTP, and shuts down. It does not host a persistent application. Poll the status endpoint for completion. No background worker is required.

Check credentials for 401/403, repository or run IDs for 404 and provider quotas for 429. A 409 can indicate a stale or used approval. A timeout returns 504. Never automatically retry a deployment. Inspect native history and the audit record before reconciling unknown or interrupted submitting states. V1 has no automatic replay. SQLite contains approval and run metadata only.

## Verification

```bash
bash ci/build.sh
bash ci/test.sh
RELEASE_SHA="$(git rev-parse HEAD)" python ci/smoke.py
```

The default suite uses MockTransport for both providers. For live read-only acceptance, push the supplied CI files to a sandbox repo, then add a failing pytest assertion on a separate branch. Wait for both runs. Supply their numeric run IDs and the successful commit SHA. Repeat with the GitLab alias and pipeline IDs when available. Log retention and token permissions apply.

```bash
LIVE_PROJECT=brandon LIVE_SUCCESS=52707460105 LIVE_FAILURE=52707465387 \
LIVE_SHA=486636ee3e2de7f7984d58afb07c16ae5a3bb042 python -m pytest -q tests/test_live.py
```

For a write acceptance test use preview, confirm once, and poll as above. Verify that replay gives 409 and that the deliberate failure branch cannot be deployed.
