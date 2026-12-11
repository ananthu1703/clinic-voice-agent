"""Starting a browser call: a short-lived LiveKit token for a fresh room, with the
receptionist agent dispatched into it."""

from datetime import timedelta
from uuid import uuid4

from fastapi import APIRouter, HTTPException, status
from livekit.api import AccessToken, RoomAgentDispatch, RoomConfiguration, VideoGrants
from pydantic import BaseModel

from app.config import get_settings

router = APIRouter(prefix="/voice", tags=["voice"])

AGENT_NAME = "receptionist"  # must match @server.rtc_session(agent_name=...) in the worker
TOKEN_TTL = timedelta(minutes=15)


class CallToken(BaseModel):
    server_url: str
    room_name: str
    participant_token: str


@router.post("/token", response_model=CallToken)
async def create_call_token() -> CallToken:
    settings = get_settings()
    if not (settings.livekit_url and settings.livekit_api_key and settings.livekit_api_secret):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Voice is not configured: set LIVEKIT_URL, LIVEKIT_API_KEY and LIVEKIT_API_SECRET.",
        )
    # One room per call: callers never share a room, and the agent starts fresh each time.
    room_name = f"call-{uuid4().hex[:12]}"
    token = (
        AccessToken(
            settings.livekit_api_key.get_secret_value(),
            settings.livekit_api_secret.get_secret_value(),
        )
        .with_identity(f"caller-{uuid4().hex[:8]}")
        .with_name("Caller")
        .with_ttl(TOKEN_TTL)
        .with_grants(
            VideoGrants(room_join=True, room=room_name, can_publish=True, can_subscribe=True)
        )
        .with_room_config(RoomConfiguration(agents=[RoomAgentDispatch(agent_name=AGENT_NAME)]))
    )
    return CallToken(
        server_url=settings.livekit_url, room_name=room_name, participant_token=token.to_jwt()
    )
