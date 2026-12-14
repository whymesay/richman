import asyncio
from collections.abc import AsyncGenerator

from anyio import CancelScope
from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from starlette.websockets import WebSocketState


class FeedUnavailable(Exception):
    pass


class FeedInactive(Exception):
    pass


async def relay_live(socket: WebSocket, updates: AsyncGenerator[BaseModel, None]) -> None:
    origin = socket.headers.get("origin")
    host = socket.headers.get("host", "").lower()
    if origin is not None and origin.lower() not in (f"http://{host}", f"https://{host}"):
        await socket.close(code=1008)
        return

    await socket.accept()

    async def send_updates() -> None:
        code = 1000
        try:
            async for update in updates:
                # A disconnect can wake the sender in the same event-loop turn, before cancellation.
                if socket.client_state is WebSocketState.DISCONNECTED:
                    return
                await socket.send_text(update.model_dump_json())
        except FeedUnavailable:
            code = 1013
        except FeedInactive:
            code = 1008
        if socket.client_state is WebSocketState.CONNECTED:
            await socket.close(code=code)

    async def wait_for_disconnect() -> None:
        while (await socket.receive())["type"] != "websocket.disconnect":
            pass

    tasks = (asyncio.create_task(send_updates()), asyncio.create_task(wait_for_disconnect()))
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except WebSocketDisconnect:
        pass
    finally:
        with CancelScope(shield=True):
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await updates.aclose()
