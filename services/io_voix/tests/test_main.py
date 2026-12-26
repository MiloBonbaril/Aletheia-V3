"""L'ordre des `io.voice.speak.audio` : faux bus, faux moteur, sans GPU ni carte son."""

import asyncio
import base64
import io
import json
import os
import sys
import time
from types import SimpleNamespace

import numpy as np
import soundfile as sf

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


def run_service(monkeypatch, messages, until, muted=True):
    """Passe `messages` au vrai main(), avec une soundboard d'un son de 1,5 s. Rend le bus."""
    class Board:
        def state(self):
            return {"sounds": [{"name": "skype", "description": ""}]}

        def clip(self, name, rate):
            return np.full(int(1.5 * rate), 0.1, dtype=np.float32) if name == "skype" else None

    async def run():
        bus = FakeBus()

        async def connect(*args, **kwargs):
            return bus

        monkeypatch.setattr(main, "MUTE_LOCAL_PLAYBACK", muted)
        monkeypatch.setattr(main.os, "nice", lambda _: 0)
        monkeypatch.setattr(main.nats, "connect", connect)
        monkeypatch.setattr(main, "build_engine", lambda: SimpleNamespace(sample_rate=44100))
        monkeypatch.setattr(main, "warmup", lambda engine: None)
        monkeypatch.setattr(main, "stream_fragment", lambda engine, text: [np.zeros(8, dtype=np.float32)])
        monkeypatch.setattr(main, "Soundboard", Board)

        service = asyncio.create_task(main.main())
        handle = await asyncio.wait_for(bus.handler, timeout=5)
        for data in messages:
            await handle(SimpleNamespace(data=json.dumps(data).encode()))
        for _ in range(200):
            if until(bus.published):
                break
            await asyncio.sleep(0.01)
        service.cancel()
        await asyncio.wait([service])
        return bus

    return asyncio.run(run())


def of(bus, subject):
    return [p for s, p in bus.published if s == subject]


def fragment(sequence, text="", is_last=False, **more):
    return {"sequence": sequence, "text": text, "is_last": is_last, "correlation_id": "c1", **more}


def test_a_sound_takes_its_place_between_two_sentences(monkeypatch):
    bus = run_service(
        monkeypatch,
        [fragment(0, "Écoute."), fragment(1, sound="skype"), fragment(2, "Voilà."), fragment(3, is_last=True)],
        lambda sent: len([1 for s, _ in sent if s == "io.voice.speak.audio"]) == 4,
    )
    chunks = of(bus, "io.voice.speak.chunk")
    assert [c["sequence"] for c in chunks if c["is_final"]] == [0, 1, 2, 3]
    assert [c["sequence"] for c in chunks] == sorted(c["sequence"] for c in chunks)

    sound = [c for c in chunks if c["sequence"] == 1]
    assert [len(base64.b64decode(c["pcm"])) for c in sound] == [2 * 44100, 44100, 0]
    assert not any(c["is_last"] or c["text"] for c in sound)
    assert max(len(json.dumps(c)) for c in chunks) < 1_000_000
    assert of(bus, "io.voice.soundboard.state")[0] == {"sounds": [{"name": "skype", "description": ""}]}

    # La bouche de l'avatar : un WAV léger, qui tient dans un message même pour 20 s.
    wav = base64.b64decode(of(bus, "io.voice.speak.audio")[1]["audio"])
    assert sf.info(io.BytesIO(wav)).samplerate == main.LIPSYNC_RATE
    assert 20 * main.LIPSYNC_RATE * 2 * 4 / 3 < 1_000_000


def test_a_sound_of_a_written_answer_plays_but_its_text_does_not(monkeypatch):
    bus = run_service(
        monkeypatch,
        [fragment(0, "Lu, pas dit.", channel="text"), fragment(1, sound="skype", channel="text"),
         fragment(2, "Pareil.", is_last=True, channel="text")],
        lambda sent: any(s == "io.voice.speak.audio" for s, _ in sent),
    )
    chunks = of(bus, "io.voice.speak.chunk")
    assert {c["sequence"] for c in chunks} == {1}
    assert all(c["is_last"] for c in chunks)  # le lecteur ferme son flux après le son


def test_an_unknown_sound_plays_nothing_and_blocks_nothing(monkeypatch):
    bus = run_service(
        monkeypatch, [fragment(0, sound="inconnu"), fragment(1, "Suite.", is_last=True)],
        lambda sent: any(s == "io.voice.speak.audio" for s, _ in sent),
    )
    assert {c["sequence"] for c in of(bus, "io.voice.speak.chunk")} == {1}
