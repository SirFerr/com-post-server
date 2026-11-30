import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app import security
from app.config import Settings


CONTRACT = json.loads((Path(__file__).parents[1] / "contracts" / "ble" / "v1.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("vector", CONTRACT["vectors"], ids=lambda vector: vector["command"]["action"])
def test_ble_v1_server_signing_and_response_verification(vector, monkeypatch):
    command = vector["command"]
    response = vector["response"]
    composter = SimpleNamespace(id=command["composterId"], device_id=response["deviceId"], secret=CONTRACT["secret"])
    monkeypatch.setattr(security, "time", SimpleNamespace(time=lambda: command["issuedAt"]))
    monkeypatch.setattr(security, "get_settings", lambda: SimpleNamespace(command_ttl_seconds=60))
    monkeypatch.setattr(security, "os", SimpleNamespace(urandom={
        16: bytes.fromhex(command["commandId"]),
        12: base64.urlsafe_b64decode(command["nonce"]),
    }.__getitem__))

    assert security.signed_command(composter, command["sessionId"], command["action"]) == command
    assert security.verify_device_response(
        composter, response["commandId"], response["status"], response["state"],
        response["deviceId"], response["signature"],
    )
    assert not security.verify_device_response(
        composter, response["commandId"], "DIFFERENT_STATUS", response["state"],
        response["deviceId"], response["signature"],
    )

@pytest.mark.parametrize("name", ["max_lifetime", "too_long", "empty_lifetime"])
def test_server_ttl_configuration_matches_firmware_limit(name):
    case = next(case for case in CONTRACT["timingCases"] if case["name"] == name)
    ttl = case["expiresAt"] - case["issuedAt"]
    if case["expected"] == "ACCEPT":
        assert Settings(command_ttl_seconds=ttl).command_ttl_seconds == ttl
    else:
        with pytest.raises(ValidationError):
            Settings(command_ttl_seconds=ttl)
