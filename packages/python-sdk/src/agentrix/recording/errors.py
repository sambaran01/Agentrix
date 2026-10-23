"""Errors raised by safe recording persistence and reading."""


class RecordingWriteError(Exception):
    """A recording could not be serialized or atomically persisted."""


class RecordingReadError(ValueError):
    """A recording is absent, unsafe, malformed, or unsupported."""
