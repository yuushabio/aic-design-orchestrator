"""Operation specs: the generic request/result contract between surfaces and backends."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from aicdo.ir.artifact import Artifact


class OpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OpResult(BaseModel):
    ok: bool = True
    messages: list[str] = Field(default_factory=list)
    artifacts: list[Artifact] = Field(default_factory=list)


class OpSpec(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    name: str
    domain: str
    summary: str
    request_model: type[OpRequest]
    result_model: type[OpResult]

    def json_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "domain": self.domain,
            "summary": self.summary,
            "request": self.request_model.model_json_schema(),
            "result": self.result_model.model_json_schema(),
        }
