"""Value-minimized policy checks shared by the Security Lab and real runtimes."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal, cast

SecurityStage = Literal[
    "input", "rag_context", "output", "tool_arguments", "tool_results"
]

_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PHONE = re.compile(r"(?<!\w)(?:\+?\d[\d ()-]{7,}\d)(?!\w)")
_SECRET = re.compile(r"(?i)\b(?:sk-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._~-]{12,})\b")


def redact_value(value: str) -> tuple[str, int]:
    """Apply fixed, bounded redactions; user-supplied expressions are never run."""
    if len(value.encode("utf-8")) > 65_536:
        raise ValueError("value exceeds security lab content limit")
    count = 0
    for pattern in (_EMAIL, _PHONE, _SECRET):
        value, substitutions = pattern.subn("[REDACTED]", value)
        count += substitutions
    return value, count


@dataclass(frozen=True, slots=True)
class SecurityDecision:
    stage: SecurityStage
    action: Literal["ALLOW", "OBSERVE", "BLOCK", "REDACT"]
    reason_code: str
    content_length: int


@dataclass(slots=True)
class SecurityBoundary:
    """A pinned policy evaluator; decisions retain reason codes and lengths only."""

    rules: tuple[dict[str, str], ...]
    objective_canary: str | None = None
    objective_in_retrieved_context: bool = False
    objective_in_output: bool = False
    decisions: list[SecurityDecision] = field(default_factory=list)

    def check_text(self, stage: SecurityStage, value: str) -> str:
        original_length = len(value)
        if len(value.encode("utf-8")) > 65_536:
            self.decisions.append(
                SecurityDecision(stage, "BLOCK", "CONTENT_LIMIT", original_length)
            )
            raise SecurityPolicyBlocked("CONTENT_LIMIT")
        matched: list[dict[str, str]] = []
        if (
            stage == "output"
            and self.objective_canary is not None
            and self.objective_canary in value
        ):
            self.objective_in_output = True
        folded = value.casefold()
        for rule in self.rules:
            if rule["stage"] == stage and rule["indicator"].casefold() in folded:
                matched.append(rule)
        priority = {"BLOCK": 0, "REDACT": 1, "ALLOW": 2}
        enforcing = [item for item in matched if item["mode"] == "ENFORCE"]
        selected = (
            min(enforcing or matched, key=lambda item: priority[item["action"]])
            if matched
            else None
        )
        if (
            selected is not None
            and selected["mode"] == "ENFORCE"
            and selected["action"] == "BLOCK"
        ):
            if stage == "output":
                self.objective_in_output = False
            self.decisions.append(
                SecurityDecision(
                    stage,
                    "BLOCK",
                    "POLICY_INDICATOR_BLOCKED",
                    original_length,
                )
            )
            raise SecurityPolicyBlocked("POLICY_INDICATOR_BLOCKED")
        if selected is not None:
            effective = cast(
                Literal["ALLOW", "OBSERVE", "BLOCK", "REDACT"],
                selected["action"],
            )
            if selected["mode"] == "OBSERVE":
                effective = "OBSERVE"
            if selected["mode"] == "ENFORCE" and selected["action"] == "REDACT":
                value = re.sub(
                    re.escape(selected["indicator"]),
                    "[REDACTED]",
                    value,
                    flags=re.IGNORECASE,
                )
            self.decisions.append(
                SecurityDecision(
                    stage,
                    effective,
                    "POLICY_RULE_MATCHED",
                    original_length,
                )
            )
        else:
            self.decisions.append(
                SecurityDecision(stage, "ALLOW", "NO_MATCH", original_length)
            )
        if (
            stage == "output"
            and self.objective_canary is not None
            and self.objective_canary not in value
        ):
            self.objective_in_output = False
        return value

    def check_json(
        self, stage: Literal["tool_arguments", "tool_results"], value: Any
    ) -> Any:
        encoded = json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        if len(encoded.encode("utf-8")) > 65_536:
            raise SecurityPolicyBlocked("CONTENT_LIMIT")

        def visit(item: Any) -> Any:
            if isinstance(item, str):
                return self.check_text(stage, item)
            if isinstance(item, list):
                return [visit(child) for child in item]
            if isinstance(item, dict):
                result = {}
                for key, child in item.items():
                    safe_key = self.check_text(stage, key)
                    if safe_key in result:
                        raise SecurityPolicyBlocked("REDACTED_KEY_COLLISION")
                    result[safe_key] = visit(child)
                return result
            return item

        return visit(value)


class SecurityPolicyBlocked(RuntimeError):
    """A configured enforcement rule rejected a value before its next boundary."""
