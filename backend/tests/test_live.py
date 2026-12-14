import asyncio
from unittest import IsolatedAsyncioTestCase

from fastapi import WebSocket
from pydantic import BaseModel

from backend.live import FeedInactive, FeedUnavailable, relay_live


class Tick(BaseModel):
    value: int


class LiveRelayTest(IsolatedAsyncioTestCase):
    async def test_disconnect_racing_a_tick_or_upstream_close_never_writes_to_the_closed_client(self):
        for error in (None, FeedUnavailable, FeedInactive):
            with self.subTest(error=error):
                started = asyncio.Event()
                disconnected = asyncio.Event()
                stopped = asyncio.Event()
                writes = []

                async def receive():
                    if not writes:
                        return {"type": "websocket.connect"}
                    await started.wait()
                    disconnected.set()
                    return {"type": "websocket.disconnect", "code": 1001}

                async def send(message):
                    writes.append(message["type"])
                    if disconnected.is_set():
                        raise RuntimeError("Unexpected ASGI message after a disconnect")

                async def updates():
                    try:
                        started.set()
                        await disconnected.wait()
                        if error:
                            raise error
                        yield Tick(value=1)
                    finally:
                        stopped.set()

                socket = WebSocket({"type": "websocket", "headers": []}, receive, send)
                async with asyncio.timeout(1):
                    await relay_live(socket, updates())
                self.assertEqual(writes, ["websocket.accept"])
                self.assertTrue(stopped.is_set())

    async def test_does_not_swallow_an_upstream_programming_error(self):
        incoming = asyncio.Queue()
        incoming.put_nowait({"type": "websocket.connect"})

        async def receive():
            return await incoming.get()

        async def send(_message):
            pass

        async def broken():
            yield Tick(value=2)
            raise RuntimeError("unexpected data path")

        socket = WebSocket({"type": "websocket", "headers": []}, receive, send)
        with self.assertRaisesRegex(RuntimeError, "unexpected data path"):
            await relay_live(socket, broken())
