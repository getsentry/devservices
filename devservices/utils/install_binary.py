from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from urllib.request import urlopen

from devservices.constants import BINARY_PERMISSIONS
from devservices.constants import DOWNLOAD_TIMEOUT
from devservices.exceptions import BinaryInstallError
from devservices.utils.console import Console
from devservices.utils.retry import retry

DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_CHUNK_SIZE = 1024 * 1024


def download_file(url: str, path: str) -> str:
    """Download url to path and return the SHA-256 hex digest of the bytes written."""
    digest = hashlib.sha256()
    # urlretrieve has no timeout, so a stalled connection would hang forever.
    # The timeout applies to connecting and to each read, not the whole download.
    with urlopen(url, timeout=DOWNLOAD_TIMEOUT) as response, open(path, "wb") as f:
        while chunk := response.read(DOWNLOAD_CHUNK_SIZE):
            digest.update(chunk)
            f.write(chunk)
    return digest.hexdigest()


def install_binary(
    binary_name: str,
    exec_path: str,
    version: str,
    url: str,
    *,
    sha256: str,
) -> None:
    console = Console()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
        temp_file = os.path.join(temp_dir, binary_name)

        console.info(f"Downloading {binary_name} {version} from {url}...")
        try:
            digest = retry(
                lambda: download_file(url, temp_file),
                retries=DOWNLOAD_ATTEMPTS,
                delay=1.0,
                backoff=2.0,
                on_retry=lambda e, remaining: console.warning(
                    f"Download failed ({e}). Retrying... ({remaining} retries left)"
                ),
            )
        except Exception as e:
            raise BinaryInstallError(
                f"Failed to download {binary_name} after {DOWNLOAD_ATTEMPTS} attempts: {e}"
            ) from e

        if digest != sha256:
            raise BinaryInstallError(
                f"Checksum mismatch for {binary_name} {version}: expected sha256 {sha256}, got {digest}"
            )

        try:
            os.chmod(temp_file, BINARY_PERMISSIONS)
        except (PermissionError, FileNotFoundError) as e:
            raise BinaryInstallError(
                f"Failed to set executable permissions: {e}"
            ) from e

        try:
            shutil.move(temp_file, exec_path)
        except (PermissionError, FileNotFoundError) as e:
            raise BinaryInstallError(
                f"Failed to move {binary_name} binary to {exec_path}: {e}"
            ) from e
