import json
from base64 import urlsafe_b64decode

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app


def _claims(jwt: str) -> dict:
    payload = jwt.split(".")[1]
    return json.loads(urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


@pytest.fixture
def voice_configured(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("LIVEKIT_URL", "wss://example.livekit.cloud")
    monkeypatch.setenv("LIVEKIT_API_KEY", "test-key")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "test-secret-test-secret-test-secret-1234")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_token_joins_a_fresh_room_and_dispatches_the_receptionist(
    database: None, voice_configured: None
) -> None:
    with TestClient(app) as client:
        first = client.post("/api/v1/voice/token").json()
        second = client.post("/api/v1/voice/token").json()

    assert first["server_url"] == "wss://example.livekit.cloud"
    assert first["room_name"] != second["room_name"]  # one room per call
    claims = _claims(first["participant_token"])
    assert claims["video"]["room"] == first["room_name"]
    assert claims["video"]["roomJoin"] is True
    assert claims["roomConfig"]["agents"][0]["agentName"] == "receptionist"
