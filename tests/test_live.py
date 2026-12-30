"""Opt-in, read-only provider acceptance checks."""

import os
from pathlib import Path

import httpx
import pytest

from app.agent import diagnose
from app.models import Settings
from app.providers import provider


@pytest.mark.skipif(not os.getenv("LIVE_PROJECT"), reason="No live repository selected")
def test_live(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    config = Settings.model_validate_json(
        Path(os.getenv("AGENT_CONFIG", "config.json")).read_text()
    )
    with httpx.Client(timeout=20) as client:
        ci = provider(config.projects[os.environ["LIVE_PROJECT"]], client)
        good = ci.get_run(int(os.environ["LIVE_SUCCESS"]))
        assert good.status == "success" and good.sha == os.environ["LIVE_SHA"]
        assert any(
            j.name == "test" and j.status == "success" for j in ci.list_jobs(good.id)
        )
        bad = diagnose(ci, int(os.environ["LIVE_FAILURE"]))
        assert bad["run"].status == "failed"
        assert any(f.category == "test_failure" and f.evidence for f in bad["findings"])
