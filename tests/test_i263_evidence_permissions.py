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


def test_tls_fixture_permissions(tmp_path):
    import os
    import stat

    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"

    cert.write_bytes(b"synthetic-cert")
    key.write_bytes(b"synthetic-key")

    os.chmod(cert, 0o644)
    os.chmod(key, 0o600)

    if os.name == "nt":
        assert stat.S_IMODE(cert.stat().st_mode) & (stat.S_IREAD | stat.S_IWRITE) == (stat.S_IREAD | stat.S_IWRITE)
        assert stat.S_IMODE(key.stat().st_mode) & (stat.S_IREAD | stat.S_IWRITE) == (stat.S_IREAD | stat.S_IWRITE)
        os.chmod(key, stat.S_IREAD)
        assert not (stat.S_IMODE(key.stat().st_mode) & stat.S_IWRITE)
        os.chmod(key, stat.S_IWRITE)
    else:
        assert stat.S_IMODE(cert.stat().st_mode) == 0o644
        assert stat.S_IMODE(key.stat().st_mode) == 0o600
