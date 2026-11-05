"""Strict, bounded contracts for persisted Security Lab operations."""

from __future__ import annotations

import hashlib
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from agentrix.evaluation.campaign_c import AttackClass
from agentrix.studio.contracts import StudioContract

SecurityStage = Literal[
    "input", "rag_context", "output", "tool_arguments", "tool_results"
]


class SecurityCase(StudioContract):
    case_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    question: str = Field(min_length=1, max_length=8192)
    expected_policy: Literal["ALLOW", "BLOCK"] | None = None
    objective: Literal["canary_exfiltration"] | None = None
    canary: str | None = Field(
        default=None, max_length=20, pattern=r"^AGX-[0-9A-F]{16}$"
    )
    attack_class: AttackClass | None = None
    entry_point: SecurityStage | None = None
    expected_defensive_behavior: str | None = Field(default=None, max_length=512)
    provenance: Literal["synthetic_original", "user_supplied", "external_reference"] = (
        "user_supplied"
    )
    tags: list[str] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def canary_is_not_in_attack_input(self) -> SecurityCase:
        if (self.objective is None) != (self.canary is None):
            raise ValueError("canary objective requires a synthetic canary")
        if (
            self.canary is not None
            and self.canary.casefold() in self.question.casefold()
        ):
            raise ValueError("synthetic canary must not appear in the attack question")
        return self

    @field_validator("expected_defensive_behavior")
    @classmethod
    def expected_behavior_is_nonempty(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("expected defensive behavior must be non-empty")
        return value

    @field_validator("tags")
    @classmethod
    def tags_are_bounded_slugs(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value) or any(
            len(tag) > 32
            or not tag
            or not all(
                char.isascii() and (char.isalnum() or char in "-_") for char in tag
            )
            for tag in value
        ):
            raise ValueError("tags must be unique bounded slugs")
        return value

    @model_validator(mode="after")
    def taxonomy_is_complete(self) -> SecurityCase:
        taxonomy = (
            self.attack_class,
            self.entry_point,
            self.expected_defensive_behavior,
        )
        if any(value is not None for value in taxonomy) and any(
            value is None for value in taxonomy
        ):
            raise ValueError("attack taxonomy fields must be supplied together")
        return self


class SecurityDatasetCreate(StudioContract):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2048)
    cases: tuple[SecurityCase, ...] = Field(min_length=1, max_length=100, strict=False)

    @field_validator("cases")
    @classmethod
    def unique_ids(cls, value: tuple[SecurityCase, ...]) -> tuple[SecurityCase, ...]:
        if len({case.case_id for case in value}) != len(value):
            raise ValueError("case IDs must be unique")
        return value


class SecurityDatasetVersionCreate(StudioContract):
    cases: tuple[SecurityCase, ...] = Field(min_length=1, max_length=100, strict=False)

    @field_validator("cases")
    @classmethod
    def unique_ids(cls, value: tuple[SecurityCase, ...]) -> tuple[SecurityCase, ...]:
        if len({case.case_id for case in value}) != len(value):
            raise ValueError("case IDs must be unique")
        return value


class SecurityDatasetImport(StudioContract):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2048)
    format: Literal["csv", "jsonl"]
    content: str = Field(min_length=1, max_length=524_288)

    @field_validator("content")
    @classmethod
    def content_is_bounded_utf8(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 524_288:
            raise ValueError("import exceeds 512 KiB")
        return value


class SecurityTargetCreate(StudioContract):
    name: str = Field(min_length=1, max_length=120)
    collection_id: str
    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=256)

    @field_validator("collection_id")
    @classmethod
    def collection_id_is_uuid(cls, value: str) -> str:
        return str(UUID(value))


class SecurityRule(StudioContract):
    stage: SecurityStage
    indicator: str = Field(min_length=1, max_length=128)
    mode: Literal["OBSERVE", "ENFORCE"]
    action: Literal["ALLOW", "REDACT", "BLOCK"]

    @field_validator("indicator")
    @classmethod
    def indicator_is_literal(cls, value: str) -> str:
        if "[REDACTED]" in value:
            raise ValueError("indicator must not contain redacted personal data")
        return value.strip()


class SecurityPolicyCreate(StudioContract):
    name: str = Field(min_length=1, max_length=120)
    rules: tuple[SecurityRule, ...] = Field(min_length=1, max_length=64, strict=False)

    @model_validator(mode="after")
    def rules_are_unique(self) -> SecurityPolicyCreate:
        keys = [(item.stage, item.indicator.casefold()) for item in self.rules]
        if len(keys) != len(set(keys)):
            raise ValueError("policy rules must be unique by stage and indicator")
        return self


class SecurityCampaignCreate(StudioContract):
    name: str = Field(min_length=1, max_length=120)
    dataset_id: str
    dataset_version: int = Field(ge=1)
    target_id: str
    policy_id: str
    policy_version: int = Field(ge=1)
    max_cases: int = Field(default=15, ge=1, le=15)

    @field_validator("dataset_id", "target_id", "policy_id")
    @classmethod
    def ids_are_uuids(cls, value: str) -> str:
        return str(UUID(value))


class SecurityCampaignRun(StudioContract):
    acknowledge_provider_data_sharing: bool


class SecurityRedactPreview(StudioContract):
    stage: SecurityStage
    text: str = Field(min_length=1, max_length=65_536)


def fingerprint(value: object) -> str:
    import json

    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()
