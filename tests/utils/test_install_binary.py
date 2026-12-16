from __future__ import annotations

import hashlib
import io
import os
import pathlib
import stat
from unittest import mock

import pytest

from devservices.constants import DOWNLOAD_TIMEOUT
from devservices.exceptions import BinaryInstallError
from devservices.utils.install_binary import download_file
from devservices.utils.install_binary import install_binary

DIGEST = hashlib.sha256(b"binary").hexdigest()


@mock.patch(
    "devservices.utils.install_binary.download_file",
    side_effect=Exception("Connection error"),
)
def test_install_docker_compose_connection_error(
    mock_download_file: mock.Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(
        BinaryInstallError,
        match="Failed to download binary-name after 3 attempts: Connection error",
    ):
        install_binary(
            "binary-name",
            "exec_path",
            "1.0.0",
            "http:://example.com",
            sha256=DIGEST,
        )
        captured = capsys.readouterr()
        assert (
            "Downloading binary-name 1.0.0 from http:://example.com..." in captured.out
        )
        assert "Download failed. Retrying in 1 seconds... (Attempt 1/2)" in captured.out
        assert "Download failed. Retrying in 1 seconds... (Attempt 2/2)" in captured.out


@mock.patch("devservices.utils.install_binary.download_file", return_value=DIGEST)
def test_install_docker_compose_chmod_file_not_found_error(
    mock_download_file: mock.Mock,
) -> None:
    with pytest.raises(
        BinaryInstallError,
        match=r"Failed to set executable permissions: \[Errno 2\] No such file or directory:.*",
    ):
        install_binary(
            "binary-name",
            "exec_path",
            "1.0.0",
            "http:://example.com",
            sha256=DIGEST,
        )


@mock.patch("devservices.utils.install_binary.download_file", return_value=DIGEST)
@mock.patch("devservices.utils.install_binary.os.chmod")
def test_install_docker_compose_shutil_file_not_found_error(
    mock_chmod: mock.Mock,
    mock_download_file: mock.Mock,
) -> None:
    with pytest.raises(
        BinaryInstallError,
        match=r"Failed to move binary-name binary to.*",
    ):
        install_binary(
            "binary-name",
            "exec_path",
            "1.0.0",
            "http:://example.com",
            sha256=DIGEST,
        )


@mock.patch("devservices.utils.install_binary.download_file", return_value=DIGEST)
@mock.patch(
    "devservices.utils.install_binary.os.chmod",
    side_effect=PermissionError("Insufficient Permissions"),
)
def test_install_docker_compose_chmod_permission_error(
    mock_chmod: mock.Mock,
    mock_download_file: mock.Mock,
) -> None:
    with pytest.raises(
        BinaryInstallError,
        match=r"Failed to set executable permissions: Insufficient Permissions",
    ):
        install_binary(
            "binary-name",
            "exec_path",
            "1.0.0",
            "http:://example.com",
            sha256=DIGEST,
        )


@mock.patch("devservices.utils.install_binary.download_file", return_value=DIGEST)
@mock.patch("devservices.utils.install_binary.os.chmod")
@mock.patch(
    "devservices.utils.install_binary.shutil.move",
    side_effect=PermissionError("Insufficient Permissions"),
)
def test_install_docker_compose_shutil_move_permission_error(
    mock_chmod: mock.Mock,
    mock_download_file: mock.Mock,
    mock_move: mock.Mock,
) -> None:
    with pytest.raises(
        BinaryInstallError,
        match=r"Failed to move binary-name binary to.*",
    ):
        install_binary(
            "binary-name",
            "exec_path",
            "1.0.0",
            "http:://example.com",
            sha256=DIGEST,
        )


@mock.patch("devservices.utils.install_binary.urlopen")
def test_download_file_uses_timeout(
    mock_urlopen: mock.Mock, tmp_path: pathlib.Path
) -> None:
    mock_urlopen.return_value.__enter__.return_value = io.BytesIO(b"binary")
    path = tmp_path / "binary-name"

    digest = download_file("https://example.com/binary", str(path))

    mock_urlopen.assert_called_once_with(
        "https://example.com/binary", timeout=DOWNLOAD_TIMEOUT
    )
    assert path.read_bytes() == b"binary"
    assert digest == DIGEST


@mock.patch("devservices.utils.retry.time.sleep")
@mock.patch(
    "devservices.utils.install_binary.download_file",
    side_effect=[TimeoutError("timed out"), DIGEST],
)
@mock.patch("devservices.utils.install_binary.os.chmod")
@mock.patch("devservices.utils.install_binary.shutil.move")
def test_install_binary_retries_stalled_download(
    mock_move: mock.Mock,
    mock_chmod: mock.Mock,
    mock_download_file: mock.Mock,
    mock_sleep: mock.Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_binary(
        "binary-name",
        "exec_path",
        "1.0.0",
        "https://example.com/binary",
        sha256=DIGEST,
    )

    assert mock_download_file.call_count == 2
    mock_sleep.assert_called_once_with(1.0)
    mock_move.assert_called_once()
    assert "Download failed (timed out)" in capsys.readouterr().out


@mock.patch("devservices.utils.install_binary.urlopen")
def test_install_binary_rejects_checksum_mismatch(
    mock_urlopen: mock.Mock, tmp_path: pathlib.Path
) -> None:
    mock_urlopen.return_value.__enter__.return_value = io.BytesIO(b"tampered")
    exec_path = tmp_path / "binary-name"
    actual = hashlib.sha256(b"tampered").hexdigest()

    with pytest.raises(
        BinaryInstallError,
        match=f"Checksum mismatch for binary-name 1.0.0: expected sha256 {DIGEST}, got {actual}",
    ):
        install_binary(
            "binary-name",
            str(exec_path),
            "1.0.0",
            "https://example.com/binary",
            sha256=DIGEST,
        )

    assert not exec_path.exists()


@mock.patch("devservices.utils.install_binary.urlopen")
def test_install_binary_installs_matching_checksum(
    mock_urlopen: mock.Mock, tmp_path: pathlib.Path
) -> None:
    mock_urlopen.return_value.__enter__.return_value = io.BytesIO(b"binary")
    exec_path = tmp_path / "binary-name"

    install_binary(
        "binary-name",
        str(exec_path),
        "1.0.0",
        "https://example.com/binary",
        sha256=DIGEST,
    )

    assert exec_path.read_bytes() == b"binary"
    assert stat.S_IMODE(os.stat(exec_path).st_mode) == 0o755
