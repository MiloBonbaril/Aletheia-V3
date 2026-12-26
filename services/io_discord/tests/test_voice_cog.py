import asyncio
import base64
import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DISCORD_TOKEN", "x")
os.environ.setdefault("DISCORD_USER_ID", "1")
os.environ.setdefault("TEXT_CHANNEL_ID", "1")
os.environ.setdefault("DISCORD_GUILD_ID", "42")

import cogs.voice as voice_cog


class FakeMsg:
    def __init__(self, payload: dict):
        self.data = json.dumps(payload).encode()


class FakeVoiceClient:
    def __init__(self, connected: bool):
        self._connected = connected
        self.played = []

    def is_connected(self):
        return self._connected

    def play(self, source, after=None):
        frames = []
        while (frame := source.read()):
            frames.append(frame)
        self.played.append(frames)
        if after:
            after(None)


class FakeGuild:
    def __init__(self, voice_client):
        self.voice_client = voice_client


class FakeBot:
    def __init__(self, guild):
        self.loop = asyncio.get_running_loop()
        self._guild = guild

    def get_guild(self, guild_id):
        return self._guild


class FakeNC:
    def __init__(self):
        self.published = []

    async def publish(self, subject, data):
        self.published.append((subject, json.loads(data.decode())))


def make_cog(vc):
    cog = voice_cog.Voice.__new__(voice_cog.Voice)
    cog.logger = logging.getLogger("test.voice")
    cog.bot = FakeBot(FakeGuild(vc))
    cog.speak_queue = asyncio.Queue()
    cog.speech = None
    cog.nc = FakeNC()
    return cog


START, END = "io.voice.speak.start", "io.voice.speak.end"


def chunk(index, *, pcm=b"", final=False, last=False, sequence=0):
    return FakeMsg({
        "sequence": sequence, "chunk": index, "pcm": base64.b64encode(pcm).decode(),
        "sample_rate": 44100, "is_final": final, "is_last": last, "text": "Salut.",
        "correlation_id": "c1",
    })


SOUND = b"\x10\x27" * 4410  # 100 ms


async def _drain(cog):
    task = asyncio.ensure_future(cog._playback_loop())
    await asyncio.wait_for(cog.speak_queue.join(), timeout=1)
    await asyncio.sleep(0.01)  # laisse partir les publications programmées
    task.cancel()


def subjects(cog):
    return [subject for subject, _ in cog.nc.published]


def test_one_stream_is_queued_for_a_whole_answer():
    async def scenario():
        cog = make_cog(FakeVoiceClient(connected=True))
        await cog._on_speak_chunk(chunk(0, pcm=SOUND))
        await cog._on_speak_chunk(chunk(1, final=True))
        await cog._on_speak_chunk(chunk(0, pcm=SOUND, sequence=1, last=True))
        assert cog.speak_queue.qsize() == 1

    asyncio.run(scenario())


def test_failed_fragment_in_the_middle_of_an_answer_is_ignored():
    async def scenario():
        cog = make_cog(FakeVoiceClient(connected=True))
        await cog._on_speak_chunk(chunk(0, final=True))
        assert cog.speak_queue.empty()

    asyncio.run(scenario())


def test_playback_loop_plays_into_connected_voice_client():
    async def scenario():
        vc = FakeVoiceClient(connected=True)
        cog = make_cog(vc)
        await cog._on_speak_chunk(chunk(0, pcm=SOUND, last=True))
        await cog._on_speak_chunk(chunk(1, final=True, last=True))
        await _drain(cog)
        assert len(vc.played) == 1 and len(vc.played[0]) == 5
        common = {"sequence": 0, "is_last": True, "correlation_id": "c1"}
        assert cog.nc.published == [(START, {**common, "text": "Salut."}), (END, common)]

    asyncio.run(scenario())


def test_playback_loop_drops_audio_when_not_connected():
    async def scenario():
        vc = FakeVoiceClient(connected=False)
        cog = make_cog(vc)
        await cog._on_speak_chunk(chunk(0, pcm=SOUND, last=True))
        await _drain(cog)
        await cog._on_speak_chunk(chunk(1, pcm=SOUND, last=True))  # reste du fragment jeté
        await cog._on_speak_chunk(chunk(2, final=True, last=True))
        await asyncio.sleep(0.01)
        assert vc.played == [] and cog.speak_queue.empty()
        # Rien n'est joué, mais la fin part quand même : le lobe_frontal l'attend.
        assert subjects(cog) == [START, END]
        assert cog.nc.published[-1][1]["is_last"] is True

    asyncio.run(scenario())


def test_empty_last_marker_ends_the_answer_without_opening_the_player():
    async def scenario():
        vc = FakeVoiceClient(connected=True)
        cog = make_cog(vc)
        await cog._on_speak_chunk(chunk(0, final=True, last=True, sequence=3))
        await _drain(cog)
        assert vc.played == []
        assert subjects(cog) == [START, END]

    asyncio.run(scenario())


def test_end_is_published_when_play_raises():
    class BrokenVoiceClient(FakeVoiceClient):
        def play(self, source, after=None):
            raise RuntimeError("Not connected to voice.")

    async def scenario():
        cog = make_cog(BrokenVoiceClient(connected=True))
        await cog._on_speak_chunk(chunk(0, pcm=SOUND, last=True))
        await _drain(cog)
        assert subjects(cog) == [START, END]

    asyncio.run(scenario())


def test_end_is_published_when_the_voice_client_stops_in_the_middle():
    class LeavingVoiceClient(FakeVoiceClient):
        def play(self, source, after=None):
            source.read()  # une trame, puis /voice leave
            after(None)

    async def scenario():
        cog = make_cog(LeavingVoiceClient(connected=True))
        await cog._on_speak_chunk(chunk(0, pcm=SOUND, last=True))
        await _drain(cog)
        assert subjects(cog) == [START, END]

    asyncio.run(scenario())


def test_speech_source_is_raw_pcm():
    source = voice_cog._SpeechSource(voice_cog.SpeechStream(lambda *_: None))
    assert isinstance(source, voice_cog.discord.AudioSource)
    assert source.is_opus() is False
