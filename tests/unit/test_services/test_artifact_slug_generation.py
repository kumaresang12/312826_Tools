import re

import pytest
from fastapi import HTTPException, status

from reinvention_ai_tools.backend.services.artifact_service import ArtifactService


def test_build_artifact_slug_is_deterministic_for_same_key():
    filename = "Output Report.JSON"
    idempotency_key = "run-123-step-1-artifact-1"

    slug_one = ArtifactService._build_artifact_slug(filename, idempotency_key)
    slug_two = ArtifactService._build_artifact_slug(filename, idempotency_key)

    assert slug_one == slug_two
    assert re.fullmatch(r"[a-z0-9-]+-[a-f0-9]{12}", slug_one)


def test_build_artifact_slug_differs_for_different_idempotency_keys():
    filename = "output.json"

    slug_one = ArtifactService._build_artifact_slug(filename, "key-one")
    slug_two = ArtifactService._build_artifact_slug(filename, "key-two")

    assert slug_one != slug_two
    assert slug_one.startswith("output-")
    assert slug_two.startswith("output-")


def test_build_artifact_slug_normalizes_and_falls_back_to_artifact():
    slug = ArtifactService._build_artifact_slug("%%% .json", "same-key")

    assert slug.startswith("artifact-")
    assert "--" not in slug


def test_build_artifact_slug_truncates_base_slug():
    long_filename = ("very-long_name__" * 20) + ".json"
    slug = ArtifactService._build_artifact_slug(long_filename, "idempotency-key")
    base, _, suffix = slug.rpartition("-")

    assert len(base) <= ArtifactService._SLUG_BASE_MAX_LEN
    assert len(suffix) == ArtifactService._SLUG_SUFFIX_LEN


def test_build_artifact_slug_rejects_empty_idempotency_key():
    with pytest.raises(HTTPException) as exc:
        ArtifactService._build_artifact_slug("output.json", "   ")

    assert exc.value.status_code == status.HTTP_400_BAD_REQUEST
    assert "idempotency_key" in str(exc.value.detail)


def test_canonicalize_artifact_id_repairs_collapsed_scheme():
    actual = ArtifactService._canonicalize_artifact_id("artifact:/acme/structured_json/report")

    assert actual == "artifact://acme/structured_json/report"


def test_parse_artifact_id_accepts_collapsed_scheme():
    tenant, artifact_type, slug = ArtifactService._parse_artifact_id(
        "artifact:/acme/structured_json/report"
    )

    assert tenant == "acme"
    assert artifact_type == "structured_json"
    assert slug == "report"
