"""Live updates for the dashboard via Postgres LISTEN/NOTIFY.

Services call `notify()` inside their transaction, so the signal is delivered only when
the change commits: the dashboard never sees a booking that was rolled back. Works across
processes (the voice worker and the API are separate) without a message broker.

Events are signals ("appointments changed"), not data: the dashboard refetches, so a
missed event can't leave it showing something wrong.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

import asyncpg
from sqlalchemy import make_url, text
from sqlmodel.ext.asyncio.session import AsyncSession

CHANNEL = "clinic_events"
Topic = Literal["appointments", "requests", "calls"]


async def notify(session: AsyncSession, topic: Topic) -> None:
    await session.exec(  # type: ignore[call-overload]
        text("SELECT pg_notify(:channel, :payload)"),
        params={"channel": CHANNEL, "payload": json.dumps({"topic": topic})},
    )


@asynccontextmanager
async def listen(database_url: str) -> AsyncIterator[asyncio.Queue[str]]:
    """A queue of topics, fed by a dedicated LISTEN connection (outside the pool, since it
    stays open for the life of the stream). LISTEN is active on entry."""
    dsn = make_url(database_url).set(drivername="postgresql").render_as_string(hide_password=False)
    connection = await asyncpg.connect(dsn)
    queue: asyncio.Queue[str] = asyncio.Queue()

    def on_notify(_conn: object, _pid: int, _channel: str, payload: str) -> None:
        queue.put_nowait(json.loads(payload)["topic"])

    await connection.add_listener(CHANNEL, on_notify)
    try:
        yield queue
    finally:
        await connection.close()
