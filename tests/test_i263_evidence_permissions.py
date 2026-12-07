import sys
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "scripts")
)

import i263_install_fresh as m


def test_root_assigns_container_ownership():
    evidence = Mock()

    with patch.object(m.os, "geteuid", return_value=0, create=True), \
         patch.object(m.os, "chown", create=True) as chown:
        m.create_evidence_dir(evidence)

    evidence.mkdir.assert_called_once_with(mode=0o700)
    chown.assert_called_once_with(evidence, 10001, 10001)


def test_nonroot_preserves_ownership():
    evidence = Mock()

    with patch.object(m.os, "geteuid", return_value=10001, create=True), \
         patch.object(m.os, "chown", create=True) as chown:
        m.create_evidence_dir(evidence)

    evidence.mkdir.assert_called_once_with(mode=0o700)
    chown.assert_not_called()
