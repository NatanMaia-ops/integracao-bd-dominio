import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from i263_bootstrap import (
    HISTORICAL_IMAGE_ID,
    OCI_CONFIG_IMAGE_ID,
    resolve_image_id,
)


def test_default_image_identity(monkeypatch):
    monkeypatch.delenv("IBD_APPROVED_IMAGE_ID", raising=False)
    assert resolve_image_id() == HISTORICAL_IMAGE_ID


@pytest.mark.parametrize(
    "digest",
    [HISTORICAL_IMAGE_ID, OCI_CONFIG_IMAGE_ID],
)
def test_approved_image_identity(monkeypatch, digest):
    monkeypatch.setenv("IBD_APPROVED_IMAGE_ID", digest)
    assert resolve_image_id() == digest


@pytest.mark.parametrize("digest", ["", "invalid", "sha256:" + "0" * 64])
def test_unknown_image_identity(monkeypatch, digest):
    monkeypatch.setenv("IBD_APPROVED_IMAGE_ID", digest)
    with pytest.raises(ValueError, match="UNAPPROVED_IMAGE_ID"):
        resolve_image_id()
