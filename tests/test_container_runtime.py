from pathlib import Path
import os
import pytest

from sellbird import container_runtime as runtime

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Docker Linux mode checks")


@pytest.fixture
def directories(tmp_path, monkeypatch):
    state, login = tmp_path / "private-state", tmp_path / "private-login"
    state.mkdir(mode=0o700)
    login.mkdir(mode=0o700)
    # Also run in a root test executor without normalizing the production check.
    monkeypatch.setattr(runtime.os, "getuid", lambda: state.stat().st_uid or 1000)
    if state.stat().st_uid == 0:
        pytest.skip("owner check requires non-root test executor")
    return state, login


def test_private_mounts_accept_distinct_owner_only_dirs(directories):
    runtime.check_private_dirs(*directories)


def test_broad_permissions_and_reused_mounts_are_refused(directories):
    state, login = directories
    with pytest.raises(runtime.ContainerSecurityError, match="separate"):
        runtime.check_private_dirs(state, state)
    state.chmod(0o755)
    with pytest.raises(runtime.ContainerSecurityError, match="0700"):
        runtime.check_private_dirs(state, login)


def test_symlink_mount_and_root_are_refused(directories, monkeypatch):
    state, login = directories
    alias = state.parent / "alias"
    alias.symlink_to(state, target_is_directory=True)
    with pytest.raises(runtime.ContainerSecurityError, match="real"):
        runtime.check_private_dirs(alias, login)
    monkeypatch.setattr(runtime.os, "getuid", lambda: 0)
    with pytest.raises(runtime.ContainerSecurityError, match="root"):
        runtime.check_private_dirs(state, login)


def test_image_runtime_sets_private_umask(monkeypatch):
    monkeypatch.setenv("SELLBIRD_DOCKER_IMAGE", "1")
    monkeypatch.setenv("SELLBIRD_HOME", "/state")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/sellbird")))
    monkeypatch.setattr(Path, "is_file", lambda path: str(path) == "/.dockerenv")
    calls = []
    monkeypatch.setattr(runtime, "check_private_dirs", lambda state, login: calls.append((state, login)))
    monkeypatch.setattr(runtime.os, "umask", lambda mask: calls.append(mask))
    runtime.prepare_image_runtime()
    assert calls == [(Path("/state"), Path("/home/sellbird")), 0o077]
