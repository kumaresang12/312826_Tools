"""Shared utilities for artifact ID normalization."""


def canonicalize_artifact_id(artifact_id: str) -> str:
    """Restore artifact URI scheme when path handling collapses 'artifact://' to 'artifact:/'."""
    candidate = (artifact_id or "").strip()
    if candidate.startswith("artifact:/") and not candidate.startswith("artifact://"):
        return candidate.replace("artifact:/", "artifact://", 1)
    return candidate
