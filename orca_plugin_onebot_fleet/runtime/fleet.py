"""Shared gateway and Orca public CLI adapter. No personal identities or host-specific paths."""

import sys
from pathlib import Path

import desktop

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
ORCA = Path(desktop.PROFILE["orca"])

from onebot_fleet.gateway_client import GatewayClient, GatewayError  # noqa: E402 - isolated runtime path is configured above
from onebot_fleet.orca_bot import Adapter  # noqa: E402 - isolated runtime path is configured above
from onebot_fleet.orca_bot_cli import OrcaCLI  # noqa: E402 - isolated runtime path is configured above
from onebot_fleet.orca_bot_config import OrcaConfig  # noqa: E402 - isolated runtime path is configured above
from onebot_fleet.orca_bot_store import OrcaStore  # noqa: E402 - isolated runtime path is configured above

__all__ = ["GatewayClient", "GatewayError", "Adapter", "OrcaCLI", "OrcaConfig", "OrcaStore", "ORCA"]
