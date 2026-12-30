from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid")
    platform: Literal["github", "gitlab"]
    repo: str = Field(pattern=r"^[\w.-]+(/[\w.-]+)+$")
    read: str
    write: str
    workflow: str
    default: str = "main"
    base: HttpUrl | None = None

    @model_validator(mode="after")
    def validate_project(self):
        if self.read == self.write or any(
            x in (".", "..") for x in self.repo.split("/")
        ):
            raise ValueError("Invalid credentials or path")
        if self.platform == "gitlab":
            if (
                not self.base
                or self.base.scheme != "https"
                or self.base.username
                or self.base.password
                or self.base.query
                or self.base.fragment
                or self.workflow != ".gitlab-ci.yml"
            ):
                raise ValueError("GitLab requires HTTPS base and .gitlab-ci.yml")
        elif self.workflow != "ci.yml" or self.repo.count("/") != 1:
            raise ValueError("Expected owner/repository and ci.yml")
        return self


class Settings(BaseModel):
    projects: dict[str, Project]
    targets: dict[str, list[Literal["test"]]]


class Branch(BaseModel):
    name: str
    sha: str = Field(pattern="^[a-f0-9]{40}$")


class Status(BaseModel):
    id: int
    url: str
    raw: str
    status: Literal[
        "queued", "running", "success", "failed", "cancelled", "skipped", "unknown"
    ]


class Run(Status):
    ref: str
    sha: str
    workflow: str
    source: str


class Job(Status):
    name: str
    stage: str


class Logs(BaseModel):
    state: Literal["available", "waiting", "unavailable"]
    text: str = ""


class Plan(BaseModel):
    project: str
    branch: Branch
    workflow: str
    environment: Literal["test"]
    operation: str = (
        "Build, test and smoke-test a temporary HTTP service on the CI runner"
    )
    run_id: int
    job_id: int | None = None
    repo: str
    instance: str
    default: str


class CIProvider(Protocol):
    def list_branches(self) -> list[Branch]: ...
    def list_runs(self, ref: str | None) -> list[Run]: ...
    def get_run(self, run_id: int) -> Run: ...
    def list_jobs(self, run_id: int) -> list[Job]: ...
    def get_job_logs(self, job_id: int) -> Logs: ...
    def trigger_deploy(self, approved_request: Plan) -> dict: ...
