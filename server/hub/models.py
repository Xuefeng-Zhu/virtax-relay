"""Public writes. Provider secrets never belong to project configuration."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Annotated[str, Field(min_length=1, max_length=100)]
Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class Project(Input):
    name: Name
    workspace_id: Id


class Member(Input):
    actor_id: Id
    role: Literal["owner", "developer", "viewer", "revoked"]


class SourceDecision(Input):
    action: Literal["approve", "revoke"]
    version: int = Field(gt=0)


class Repository(Input):
    type: Literal["github"]
    repo: str = Field(
        pattern=r"^[a-zA-Z0-9_-][a-zA-Z0-9_.-]*/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*$", max_length=192
    )
    branch: str = Field(default="main", pattern=r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$", max_length=200)
    path: str = Field(default=".", pattern=r"^[A-Za-z0-9_.-][A-Za-z0-9_./-]*$", max_length=256)

    @model_validator(mode="after")
    def clean(self):
        if ".." in self.branch or ".." in self.path.split("/") or "//" in self.branch:
            raise ValueError("Invalid source path")
        return self


class Image(Input):
    type: Literal["image"]
    image: str = Field(pattern=r"^[a-z0-9][a-z0-9./_:-]*@sha256:[0-9a-f]{64}$", max_length=400)


class Managed(Input):
    type: Literal["managed"]
    mode: Literal["persistent", "cache", "strict"] | None = None


class Config(Input):
    build: str = Field(default="", max_length=512)
    start: str = Field(default="", max_length=512)
    port: int = Field(default=8080, ge=1, le=65535)
    domain: str = Field(default="", pattern=r"^[A-Za-z0-9.-]*$", max_length=253)
    health_path: str = Field(default="/health", pattern=r"^/[A-Za-z0-9_./-]*$", max_length=255)
    cpu: int = Field(default=1, ge=1, le=128)
    memory_mb: int = Field(default=512, ge=64, le=1048576)
    variables: list[Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")]] = Field(
        default_factory=list, max_length=128
    )

    @model_validator(mode="after")
    def no_credentials(self):
        if re.search(
            r"(?i)(?:password|token|secret|key)\s*[=:]|://[^ /]*@|[\r\n\x00]",
            self.build + " " + self.start,
        ):
            raise ValueError("Use references")
        return self


class Service(Input):
    name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9-]{0,62}$")
    kind: Literal["app", "postgres", "redis"]
    source: Repository | Image | Managed = Field(discriminator="type")
    config: Config | None = None

    @model_validator(mode="after")
    def check(self):
        if isinstance(self.source, Managed):
            if self.config or self.kind == "app":
                raise ValueError("Managed service required")
            if self.kind == "postgres" and self.source.mode in (None, "strict"):
                self.source.mode = "strict"
            elif self.kind != "redis" or self.source.mode not in ("cache", "persistent"):
                raise ValueError("Choose a matching persistence policy")
        elif self.kind != "app":
            raise ValueError("Application source required")
        return self


class Task(Input):
    name: Name
    description: str = Field(min_length=1, max_length=2000)
    service_id: Id


class Restore(Input):
    environment_id: Id


class Action(Input):
    action: Id
    version: int = Field(ge=1)
    candidate_id: Id | None = None
    environment_id: Id | None = None
    message: str | None = Field(default=None, max_length=4000)
    review_id: Id | None = None
