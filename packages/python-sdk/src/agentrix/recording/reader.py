"""Bounded, schema-checked reads of persisted recordings without code loading."""

import json
from pathlib import Path
from typing import NoReturn

from pydantic import ValidationError

from agentrix.artifacts import contains_symlink_component
from agentrix.recording.canonical import parse_canonical_json
from agentrix.recording.errors import RecordingReadError
from agentrix.recording.models import Recording, is_canonical_uuid
from agentrix.recording.redaction import redact_recording
from agentrix.recording.writer import MAX_RECORDING_BYTES


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"non-finite JSON number {value} is not permitted")


def _has_provider_metadata(document: dict[str, object]) -> bool:
    interactions = document.get("interactions")
    if not isinstance(interactions, list):
        return False
    for interaction in interactions:
        if not isinstance(interaction, dict):
            continue
        if interaction.get("boundary_type") != "model":
            continue
        error = interaction.get("error")
        if isinstance(error, dict) and error.get("provider_request_id") is not None:
            return True
        response = interaction.get("response")
        if not isinstance(response, dict):
            continue
        canonical_json = response.get("canonical_json")
        if not isinstance(canonical_json, str):
            continue
        try:
            value = parse_canonical_json(canonical_json)
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict) and value.get("provider_model_id") is not None:
            return True
    return False


def read_recording(
    recording_id: str,
    recording_dir: str | Path = Path(".agentrix/recordings"),
    *,
    max_recording_bytes: int = MAX_RECORDING_BYTES,
) -> Recording:
    """Read, validate, and re-redact supported recording schemas."""
    if not is_canonical_uuid(recording_id):
        raise RecordingReadError("Invalid recording ID; expected a canonical UUID.")
    if type(max_recording_bytes) is not int or max_recording_bytes <= 0:
        raise ValueError("max_recording_bytes must be a positive integer")
    root = Path(recording_dir)
    directory = root / recording_id
    path = directory / "recording.json"
    if contains_symlink_component(path):
        raise RecordingReadError("Recording path must not be a symbolic link.")
    try:
        with path.open("rb") as recording_file:
            payload = recording_file.read(max_recording_bytes + 1)
    except FileNotFoundError:
        raise RecordingReadError(f"Recording {recording_id!r} was not found.") from None
    except OSError:
        raise RecordingReadError("Recording could not be read safely.") from None
    if len(payload) > max_recording_bytes:
        raise RecordingReadError("Recording exceeds the maximum size limit.")
    try:
        document = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        raise RecordingReadError("Recording is malformed JSON.") from None
    if not isinstance(document, dict):
        raise RecordingReadError("Recording must contain a JSON object.")
    version = document.get("recording_schema_version")
    if type(version) is not int or version not in (1, 2, 3, 4, 5, 6, 7):
        raise RecordingReadError(
            "Unsupported recording schema version; this reader supports versions "
            "1, 2, 3, 4, 5, 6, and 7."
        )
    provider_metadata_present = _has_provider_metadata(document)
    if provider_metadata_present and version not in (4, 5, 6, 7):
        raise RecordingReadError(
            "Provider model and failure request metadata require recording schema "
            "v4, v5, v6, or v7."
        )
    try:
        recording = Recording.model_validate_json(payload, strict=True)
        if recording.recording_id != recording_id:
            raise ValueError("recording ID does not match its requested path")
        if recording.canonicalization_version == "agentrix-json-v1":
            for captured in (
                recording.agent_input,
                *(
                    payload
                    for interaction in recording.interactions
                    for payload in (
                        interaction.request_arguments,
                        interaction.idempotency_key,
                        interaction.response,
                    )
                ),
            ):
                if captured is not None and captured.canonical_json is not None:
                    parse_canonical_json(captured.canonical_json)
        return redact_recording(recording)
    except (RecursionError, TypeError, ValueError, ValidationError):
        raise RecordingReadError(
            "Recording does not match its declared schema version."
        ) from None
