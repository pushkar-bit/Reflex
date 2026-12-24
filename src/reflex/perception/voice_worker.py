"""Streaming SSE support check note: live voice worker wiring for ConcurrentRuntime."""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

from reflex.perception.interruption import InterruptionController
from reflex.perception.voice_listener import AudioError, SoundDeviceChunkReader


def make_live_voice_worker(
    reader: SoundDeviceChunkReader,
    controller: InterruptionController,
) -> Callable[[asyncio.Event], Awaitable[None]]:
    """Build an asyncio voice worker connecting SoundDeviceChunkReader -> InterruptionController."""

    async def _worker(stop_event: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, reader.open)
        except AudioError as exc:
            controller.handle_audio_error(exc)
            await stop_event.wait()
            return
        try:
            while not stop_event.is_set():
                try:
                    chunk = await loop.run_in_executor(None, reader.read_chunk)
                except AudioError as exc:
                    controller.handle_audio_error(exc)
                    break
                controller.process_audio_chunk(chunk)
                await asyncio.sleep(0)
        finally:
            await loop.run_in_executor(None, reader.close)

    return _worker
