"""Fail closed on unsafe mounts in the hardened Docker image."""
from __future__ import annotations

import os
import stat
from pathlib import Path


class ContainerSecurityError(RuntimeError):
    """The operator must fix the private deployment directories."""


def check_private_dirs(state: Path, login: Path) -> None:
    """Require distinct, owner-only, writable directories and a non-root UID.

    Bind source paths are chosen by the operator. These checks cannot tell
    whether a private directory is their normal home, so the Compose docs
    also require explicit dedicated directories.
    """
    if os.getuid() == 0:
        raise ContainerSecurityError("Do not run the image as root.")
    seen = set()
    for path in (state, login):
        path = Path(path)
        try:
            info = path.lstat()
        except OSError as exc:
            raise ContainerSecurityError(f"Private directory missing: {path}") from exc
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700
                or not os.access(path, os.W_OK | os.X_OK)):
            raise ContainerSecurityError(
                f"{path} must be a real, writable, mode-0700 directory "
                "owned by the selected container UID.")
        identity = (info.st_dev, info.st_ino)
        if identity in seen:
            raise ContainerSecurityError("State and Claude login must be separate directories.")
        seen.add(identity)


def prepare_image_runtime() -> None:
    if os.environ.get("SELLBIRD_DOCKER_IMAGE") != "1":
        return
    if os.name != "posix" or not Path("/.dockerenv").is_file():
        raise ContainerSecurityError("The hardened image requires Docker on Linux.")
    if os.environ.get("SELLBIRD_HOME") != "/state" or Path.home() != Path("/home/sellbird"):
        raise ContainerSecurityError("Do not override the dedicated state or login paths.")
    check_private_dirs(Path("/state"), Path("/home/sellbird"))
    # Also protect database sidecars, exports, logs and files created by child
    # processes, not only the credential files with their own secure writers.
    os.umask(0o077)
