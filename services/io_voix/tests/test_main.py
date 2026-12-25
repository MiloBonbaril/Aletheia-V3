"""L'ordre des `io.voice.speak.audio` : faux bus, faux moteur, sans GPU ni carte son."""

import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main


class FakeBus:
    def __init__(self):
        self.published = []
        self.handler = asyncio.get_running_loop().create_future()

    async def subscribe(self, subject, cb):
        self.handler.set_result(cb)

    async def publish(self, subject, data):
        self.published.append((subject, json.loads(data)))

    async def close(self):
        pass


def test_the_empty_last_fragment_does_not_overtake_the_wav_before_it(monkeypatch):
    def slow_encode(samples, sample_rate):
        if samples.size:
            time.sleep(0.05)
        return ""

    async def run():
        bus = FakeBus()

        async def connect(*args, **kwargs):
            return bus

        monkeypatch.setattr(main, "MUTE_LOCAL_PLAYBACK", True)
        monkeypatch.setattr(main.os, "nice", lambda _: 0)
        monkeypatch.setattr(main.nats, "connect", connect)
        monkeypatch.setattr(main, "build_engine", lambda: SimpleNamespace(sample_rate=44100))
        monkeypatch.setattr(main, "warmup", lambda engine: None)
        monkeypatch.setattr(main, "stream_fragment", lambda engine, text: [np.zeros(8, dtype=np.float32)])
        monkeypatch.setattr(main, "encode_wav_b64", slow_encode)

        service = asyncio.create_task(main.main())
        handle = await asyncio.wait_for(bus.handler, timeout=5)
        for sequence, text, is_last in ((0, "Salut.", False), (1, "", True)):
            data = {"sequence": sequence, "text": text, "is_last": is_last}
            await handle(SimpleNamespace(data=json.dumps(data).encode()))

        def wavs():
            return [p["sequence"] for s, p in bus.published if s == "io.voice.speak.audio"]

        for _ in range(100):
            if len(wavs()) == 2:
                break
            await asyncio.sleep(0.01)
        service.cancel()
        await asyncio.wait([service])
        assert wavs() == [0, 1]

    asyncio.run(run())
