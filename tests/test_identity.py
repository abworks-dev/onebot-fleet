"""Release metadata and operator-facing identifiers must agree after a rename."""

import json
import tomllib
from pathlib import Path

from hermes_onebot_fleet import __version__ as legacy_version
from hermes_onebot_fleet.config import Settings as LegacySettings
from onebot_fleet import __version__
from onebot_fleet.config import Settings

ROOT = Path(__file__).resolve().parents[1]


def test_release_metadata_and_entrypoint_agree():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["name"] == "onebot-fleet"
    assert project["version"] == __version__ == legacy_version == "0.8.0"
    assert project["scripts"] == {
        "onebot-fleet": "onebot_fleet.cli:main",
        "onebot-fleet-gateway": "onebot_fleet.gateway:main",
        "onebot-fleet-orca-bot": "onebot_fleet.orca_bot:main",
        "onebot-fleet-alma-bridge": "onebot_fleet.alma_bridge:main",
        "hermes-onebot-fleet": "hermes_onebot_fleet.cli:main",
    }
    assert Settings is LegacySettings
    manifest = (ROOT / "plugin" / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: onebot-fleet\n" in manifest
    assert f"version: {__version__}\n" in manifest
    assert "ONEBOT_FLEET_ALLOWED_USERS" in manifest
    assert "ONEBOT_FLEET_HOME_CHANNEL" in manifest
    assert f"version: '{__version__}'" in (ROOT / "astrbot_plugin_onebot_fleet/metadata.yaml").read_text(
        encoding="utf-8"
    )
    alma_manifest = json.loads((ROOT / "alma_plugin_onebot_fleet/manifest.json").read_text(encoding="utf-8"))
    assert alma_manifest["version"] == __version__
    assert alma_manifest["author"] == {"name": "abworks-dev"}
    assert alma_manifest["type"] == "integration"
    assert alma_manifest["engines"]["alma"] == ">=0.4.3129"
    assert alma_manifest["permissions"] == ["channels:register"]
    alma_pkg = json.loads((ROOT / "alma_plugin_onebot_fleet/package.json").read_text(encoding="utf-8"))
    assert alma_pkg["version"] == __version__
    assert alma_pkg["type"] == "module"
    assert "dependencies" not in alma_pkg
    packages = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    assert [p["version"] for p in packages if p["name"] == project["name"]] == [__version__]


def test_default_namespace_and_ledger_are_consistent():
    settings = Settings.from_mapping(
        {"accounts": [{"id": "10001", "ws_url": "ws://127.0.0.1:1", "token_env": "TOKEN"}]}
    )
    assert settings.logical_id == "onebot-fleet"
    assert settings.state_path == Path("onebot-fleet.sqlite3")
