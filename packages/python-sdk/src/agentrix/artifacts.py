"""Shared UUID-path and atomic-write primitives for local JSON artifacts."""

import os
import re
import tempfile
from pathlib import Path
from uuid import UUID

_CANONICAL_UUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


class ArtifactPathError(ValueError):
    """An artifact path contains a symbolic link at a protected level."""


def is_canonical_artifact_id(value: str) -> bool:
    if not isinstance(value, str) or not _CANONICAL_UUID.fullmatch(value):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def contains_symlink_component(path: Path) -> bool:
    return any(component.is_symlink() for component in (path, *path.parents))


def atomic_write_json_artifact(
    root: Path,
    artifact_id: str,
    filename: str,
    payload: bytes,
    *,
    temporary_prefix: str,
    label: str,
    check_root_symlink: bool = False,
) -> Path:
    """Atomically replace an artifact under a UUID-named directory."""
    directory = root / artifact_id
    if check_root_symlink and contains_symlink_component(root):
        raise ArtifactPathError(f"{label} root must not be a symbolic link.")
    if directory.is_symlink():
        raise ArtifactPathError(f"{label} directory must not be a symbolic link.")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / filename
    if directory.is_symlink() or target.is_symlink():
        raise ArtifactPathError(f"{label} path must not be a symbolic link.")

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=temporary_prefix,
            suffix=".tmp",
            dir=directory,
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(payload)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, target)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return target
