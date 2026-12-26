"""Compose must preserve atomic saves without exposing the dashboard."""
from pathlib import Path

import yaml

from sellbird.paths import PROJECT_ROOT


def service():
    return yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text())["services"]["sellbird"]


def test_compose_publishes_only_host_loopback_using_dedicated_bridge():
    config = service()
    assert "network_mode" not in config
    assert config["ports"] == ["127.0.0.1:5555:5555"]
    assert config["networks"] == ["sellbird_private"]
    assert config["command"] == ["dashboard", "--container-published"]
    assert config["init"] is True
    assert "env_file" not in config


def test_compose_has_read_only_root_and_only_private_state_mounts():
    config = service()
    assert config["read_only"] is True
    assert config["cap_drop"] == ["ALL"]
    assert config["security_opt"] == ["no-new-privileges:true"]
    assert config["platform"] == "linux/amd64"
    mounts = {mount["target"]: mount for mount in config["volumes"]}
    assert set(mounts) == {"/state", "/home/sellbird"}
    assert mounts["/state"]["source"].startswith("${SELLBIRD_STATE_DIR:?")
    assert mounts["/home/sellbird"]["source"].startswith("${SELLBIRD_CLAUDE_HOME:?")
    for mount in mounts.values():
        assert mount["type"] == "bind" and mount["bind"]["create_host_path"] is False
        assert not mount.get("read_only", False)
    assert "privileged" not in config
    assert "pid" not in config


def test_dockerfile_uses_hashed_dependencies_and_validates_installer():
    text = (PROJECT_ROOT / "Dockerfile").read_text()
    assert "--require-hashes --only-binary=:all:" in text
    assert "requirements-linux-py312.lock" in text
    assert "sha256sum -c -" in text
    assert text.index("sha256sum -c -") < text.index('bash "$installer"')
    assert "CLAUDE_CODE_VERSION" in text
    assert "ARG PYTHON_BASE_IMAGE=python:" not in text
    assert "slim-bookworm@sha256:" in text
    assert service()["build"]["args"]["PYTHON_BASE_IMAGE"].startswith("${PYTHON_BASE_IMAGE:?")
    assert "SELLBIRD_HOME=/state" in text
    assert "PYTHONSAFEPATH=1" in text
    assert "DISABLE_UPDATES=1" in text
    assert text.rfind("USER sellbird") > text.rfind("USER root")


def test_build_context_excludes_local_knowledge_and_secrets():
    patterns = (PROJECT_ROOT / ".dockerignore").read_text().splitlines()
    assert "**" in patterns
    assert "!skills/**" not in patterns
    assert "!prompts/**" not in patterns
    for name in ["product_knowledge", "email_rules", "competitive_intel"]:
        assert f"skills/{name}.md" in patterns
        assert f"!skills/{name}.md" not in patterns
    assert "!data/" not in patterns and "!.env" not in patterns
    assert "!requirements-linux-py312.lock" in patterns


def test_setup_and_atomic_training_saves_survive_reloading(tmp_path, monkeypatch):
    from sellbird import setup, dashboard
    from sellbird.config import load_config
    from sellbird.trainer import write_trained_config

    base = tmp_path / "sellbird.yaml"
    base.write_text((PROJECT_ROOT / "sellbird.yaml").read_text())
    env = tmp_path / ".env"
    env.write_text("SERPER_API_KEY=fixture_original\n")
    monkeypatch.setattr(setup, "CONFIG_FILE", base)
    monkeypatch.setattr(setup, "ENV_FILE", env)
    monkeypatch.setattr(dashboard, "ENV_FILE", env)
    wizard = setup.SetupWizard()
    wizard.env_vars = {"SERPER_API_KEY": "fixture_setup"}
    wizard.config = {"usage": {"max_daily_claude_percent": 7}}
    wizard._write_env()
    wizard._write_config()
    assert wizard.config_saved
    dashboard._write_env_file({"SERPER_API_KEY": "fixture_dashboard"})
    learned = yaml.safe_load(base.read_text())
    learned["product"]["name"] = "Fixture Product"
    local = tmp_path / "sellbird.local.yaml"
    write_trained_config(learned, local)
    learned["product"]["name"] = "Fixture Updated"
    write_trained_config(learned, local)
    assert load_config(str(local)).product.name == "Fixture Updated"
    assert load_config(str(local)).usage.max_daily_claude_percent == 7
    assert "SERPER_API_KEY=fixture_dashboard" in env.read_text()
