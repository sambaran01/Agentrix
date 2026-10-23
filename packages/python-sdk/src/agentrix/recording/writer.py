"""Atomic, bounded persistence of schema-versioned tool recordings."""

from pathlib import Path

from agentrix.artifacts import ArtifactPathError, atomic_write_json_artifact
from agentrix.recording.canonical import parse_canonical_json
from agentrix.recording.errors import RecordingWriteError
from agentrix.recording.models import Recording, is_canonical_uuid
from agentrix.recording.redaction import redact_recording

MAX_RECORDING_BYTES = 8 * 1024 * 1024


class RecordingWriter:
    def __init__(
        self,
        recording_dir: str | Path = Path(".agentrix/recordings"),
        *,
        max_recording_bytes: int = MAX_RECORDING_BYTES,
    ) -> None:
        if type(max_recording_bytes) is not int or max_recording_bytes <= 0:
            raise ValueError("max_recording_bytes must be a positive integer")
        self._recording_dir = Path(recording_dir)
        self._max_recording_bytes = max_recording_bytes

    def write(self, recording: Recording) -> Path:
        if not isinstance(recording, Recording):
            raise RecordingWriteError("Recording does not match the supported schema.")
        try:
            recording = Recording.model_validate(
                recording.model_dump(mode="python"), strict=True
            )
            if not is_canonical_uuid(recording.recording_id):
                raise RecordingWriteError("Recording has an invalid recording ID.")
            if recording.canonicalization_version == "agentrix-json-v1":
                for captured_payload in (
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
                    if (
                        captured_payload is not None
                        and captured_payload.canonical_json is not None
                    ):
                        parse_canonical_json(captured_payload.canonical_json)
            persisted = redact_recording(recording)
            payload = persisted.model_dump_json(indent=2, exclude_none=True).encode(
                "utf-8"
            )
            if len(payload) > self._max_recording_bytes:
                raise RecordingWriteError(
                    "Recording exceeds the configured size limit."
                )
            return atomic_write_json_artifact(
                self._recording_dir,
                recording.recording_id,
                "recording.json",
                payload,
                temporary_prefix=".recording-",
                label="Recording",
                check_root_symlink=True,
            )
        except RecordingWriteError:
            raise
        except ArtifactPathError as error:
            raise RecordingWriteError(str(error)) from None
        except (OSError, RecursionError, TypeError, ValueError):
            raise RecordingWriteError(
                "Recording could not be persisted safely."
            ) from None
