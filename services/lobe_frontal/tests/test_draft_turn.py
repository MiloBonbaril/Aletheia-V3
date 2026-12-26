"""Le tour brouillon (src/draft_turn.py) : quand il part, quand il meurt, qui rend le slot.
Sans NATS ni serveur. Le branchement dans main.py est dans test_draft_wiring.py."""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.draft_turn import DraftTurns, mismatch, other_speaker_has_floor  # noqa: E402

DRAFT = {"prompt": "Milo: salut", "correlation_id": "d1", "channel": "voice", "origin": "voice"}


class CountingSemaphore(asyncio.Semaphore):
    def __init__(self):
        super().__init__(1)
        self.acquired = self.released = 0

    async def acquire(self):
        await super().acquire()
        self.acquired += 1
        return True

    def release(self):
        self.released += 1
        super().release()

    def balanced(self) -> bool:
        return self.acquired == self.released and not self.locked()


class Warmer:
    def __init__(self):
        self.holds_slot = False
        self.events = []

    def cancel(self):
        self.events.append("cancel")

    def invalidate(self):
        self.events.append("invalidate")

    def schedule(self):
        self.events.append("schedule")


class Stream:
    """Un flux à la main : `send` pour un chunk, `send(None)` pour la fin, `send(exc)` pour une panne."""

    def __init__(self):
        self.queue = asyncio.Queue()
        self.closed = False

    def send(self, item):
        self.queue.put_nowait(item)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.queue.get()
        if item is None:
            raise StopAsyncIteration
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self):
        self.closed = True


class Rig:
    def __init__(self, open_error: Exception | None = None, **kwargs):
        self.semaphore = CountingSemaphore()
        self.warmer = Warmer()
        self.pending: dict = {}
        self.streams: list[Stream] = []
        self.open_error = open_error
        self.drafts = DraftTurns(self.semaphore, self.warmer, self.pending,
                                 build=lambda data, context: (data["prompt"], [{"role": "user", "content": data["prompt"]}]),
                                 open_stream=self.open_stream, **kwargs)

    async def open_stream(self, messages):
        if self.open_error:
            raise self.open_error
        self.streams.append(Stream())
        return self.streams[-1]

    def offer(self, corr="d1", prompt="Milo: salut", busy=False, queued=False, floor=(), names=None):
        self.drafts.offer({**DRAFT, "correlation_id": corr, "prompt": prompt},
                          busy=busy, queued=queued, floor=set(floor), names=names or {})

    async def start(self, corr="d1", context=True, **kwargs):
        self.offer(corr, **kwargs)
        if context:
            self.pending[corr].set_result({"history": []})
        await settle()

    def final(self, alone=True, **fields):
        data = {**DRAFT, "correlation_id": "f1", "images": [], "audio": None, "source": None, "_stale": False, **fields}
        self.drafts.on_prompt(data, alone=alone)
        return data


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)


def run(coroutine):
    return asyncio.run(coroutine)


def test_adoption_gives_the_buffered_then_the_live_chunks_and_releases_once():
    async def scenario():
        rig = Rig()
        await rig.start()
        rig.streams[0].send("a")
        rig.streams[0].send("b")
        await settle()
        final = rig.final()
        draft = await rig.drafts.adopt(final, [])
        assert draft is not None and draft.prompt == "Milo: salut"
        assert rig.semaphore.locked() and not rig.drafts.alive
        assert "f1" in rig.drafts.ignored and rig.pending == {}
        seen = []
        async with draft.slot():
            async for chunk in draft.stream():
                seen.append(chunk)
                if len(seen) == 2:
                    rig.streams[0].send("c")
                    rig.streams[0].send(None)
        await draft.aclose()  # le filet du worker : sans effet
        await settle()
        assert seen == ["a", "b", "c"]
        assert rig.streams[0].closed and rig.semaphore.balanced()
        assert rig.warmer.events[0] == "cancel" and "schedule" not in rig.warmer.events

    run(scenario())


def test_a_finished_stream_keeps_the_slot_until_the_adoption():
    async def scenario():
        rig = Rig()
        await rig.start()
        rig.streams[0].send("a")
        rig.streams[0].send(None)
        await settle()
        assert rig.semaphore.locked() and rig.drafts.alive
        draft = await rig.drafts.adopt(rig.final(), [])
        async with draft.slot():
            assert [c async for c in draft.stream()] == ["a"]
        assert rig.semaphore.balanced()

    run(scenario())


def test_adoption_before_the_context_waits_for_the_messages():
    async def scenario():
        rig = Rig()
        await rig.start(context=False)
        adoption = asyncio.create_task(rig.drafts.adopt(rig.final(), []))
        await settle()
        assert not adoption.done()
        rig.pending["d1"].set_result({"history": []})
        draft = await adoption
        assert draft.messages
        await draft.aclose()
        assert rig.semaphore.balanced()

    run(scenario())


def test_a_new_prompt_during_the_adoption_does_not_kill_the_taken_draft():
    async def scenario():
        rig = Rig()
        await rig.start(context=False)
        adoption = asyncio.create_task(rig.drafts.adopt(rig.final(), []))
        await settle()
        rig.final(correlation_id="f2", prompt="Zoé: et moi ?")
        rig.pending["d1"].set_result({"history": []})
        draft = await adoption
        assert draft is not None
        await draft.aclose()
        assert rig.semaphore.balanced()

    run(scenario())


@pytest.mark.parametrize("fields, reason", [
    ({"prompt": "Milo: salut toi"}, "texte différent"),
    ({"channel": "broadcast"}, "canal différent"),
    ({"origin": "text"}, "canal différent"),
    ({"images": ["http://x"]}, "prompt proactif ou média"),
    ({"audio": "base64"}, "prompt proactif ou média"),
    ({"source": "proactive"}, "prompt proactif ou média"),
    ({"_stale": True}, "message périmé"),
])
def test_a_different_final_kills_the_draft_at_once(fields, reason):
    async def scenario():
        rig = Rig()
        await rig.start()
        assert mismatch(DRAFT, {**DRAFT, **fields}) == reason
        final = rig.final(**fields)
        assert not rig.drafts.alive
        await settle()
        assert rig.streams[0].closed and rig.semaphore.balanced()
        assert await rig.drafts.adopt(final, []) is None
        assert rig.warmer.events[-1] == "schedule"

    run(scenario())


def test_a_final_behind_other_messages_or_with_skipped_messages_is_not_adopted():
    async def scenario():
        rig = Rig()
        await rig.start()
        final = rig.final(alone=False)
        await settle()
        assert not rig.drafts.alive and await rig.drafts.adopt(final, []) is None
        assert rig.semaphore.balanced()

        await rig.start("d2")
        final = rig.final()
        assert await rig.drafts.adopt(final, [{"prompt": "sauté"}]) is None
        await settle()
        assert rig.streams[1].closed and rig.semaphore.balanced()

    run(scenario())


def test_another_prompt_after_the_matching_final_kills_the_draft():
    async def scenario():
        rig = Rig()
        await rig.start()
        rig.final()
        other = rig.final(correlation_id="f2", prompt="Zoé: et moi ?")
        assert await rig.drafts.adopt(other, []) is None
        await settle()
        assert rig.streams[0].closed and rig.semaphore.balanced()

    run(scenario())


def test_a_newer_draft_replaces_the_former_one():
    async def scenario():
        rig = Rig()
        await rig.start()
        await rig.start("d2", prompt="Milo: salut, ça va")
        assert rig.streams[0].closed and not rig.streams[1].closed
        assert rig.drafts.current.data["correlation_id"] == "d2"
        assert "schedule" not in rig.warmer.events  # pas de préchauffe contre le nouveau
        draft = await rig.drafts.adopt(rig.final(prompt="Milo: salut, ça va"), [])
        await draft.aclose()
        assert rig.semaphore.balanced() and rig.pending == {}

    run(scenario())


def test_drafts_replaced_before_they_started_leave_the_slot_free():
    async def scenario():
        rig = Rig()
        rig.offer("d1")
        rig.offer("d2")
        rig.offer("d3")
        rig.final(prompt="autre")
        await settle()
        assert rig.streams == [] and rig.pending == {} and rig.semaphore.balanced()

    run(scenario())


def test_a_draft_with_no_final_dies_after_its_lifetime():
    async def scenario():
        rig = Rig(lifetime=0.02)
        await rig.start()
        await asyncio.sleep(0.08)
        assert not rig.drafts.alive and rig.streams[0].closed and rig.semaphore.balanced()
        assert rig.warmer.events[-1] == "schedule"

    run(scenario())


def test_the_lifetime_does_not_kill_a_draft_whose_final_is_there():
    async def scenario():
        rig = Rig(lifetime=0.02)
        await rig.start()
        final = rig.final()
        await asyncio.sleep(0.08)
        draft = await rig.drafts.adopt(final, [])
        assert draft is not None
        await draft.aclose()
        assert rig.semaphore.balanced()

    run(scenario())


def test_no_context_kills_the_draft_quietly():
    async def scenario():
        rig = Rig(context_timeout=0.02)
        await rig.start(context=False)
        await asyncio.sleep(0.08)
        assert not rig.drafts.alive and rig.streams == [] and rig.pending == {}
        assert rig.semaphore.balanced() and rig.warmer.events[-1] == "schedule"

    run(scenario())


def test_no_context_after_the_adoption_started_falls_back_to_a_normal_turn():
    async def scenario():
        rig = Rig(context_timeout=0.02)
        await rig.start(context=False)
        assert await rig.drafts.adopt(rig.final(), []) is None
        assert rig.semaphore.balanced()

    run(scenario())


@pytest.mark.parametrize("when", ["open", "read"])
def test_a_stream_error_before_the_adoption_falls_back_to_a_normal_turn(when):
    async def scenario():
        rig = Rig(open_error=RuntimeError("503") if when == "open" else None)
        await rig.start()
        if when == "read":
            rig.streams[0].send(RuntimeError("coupé"))
        await settle()
        assert not rig.drafts.alive and rig.semaphore.balanced()
        assert await rig.drafts.adopt(rig.final(), []) is None
        assert rig.semaphore.balanced()

    run(scenario())


def test_a_stream_error_after_the_adoption_reaches_the_turn():
    async def scenario():
        rig = Rig()
        await rig.start()
        rig.streams[0].send("a")
        await settle()
        draft = await rig.drafts.adopt(rig.final(), [])
        seen = []
        with pytest.raises(RuntimeError, match="coupé"):
            async with draft.slot():
                async for chunk in draft.stream():
                    seen.append(chunk)
                    rig.streams[0].send(RuntimeError("coupé"))
        assert seen == ["a"] and rig.streams[0].closed and rig.semaphore.balanced()

    run(scenario())


def test_closing_an_adopted_draft_early_closes_the_stream():
    async def scenario():
        rig = Rig()
        await rig.start()
        draft = await rig.drafts.adopt(rig.final(), [])
        async with draft.slot():
            pass
        assert rig.streams[0].closed and rig.semaphore.balanced()

    run(scenario())


@pytest.mark.parametrize("kwargs", [
    {"busy": True},
    {"queued": True},
    {"floor": ["42"], "names": {"42": "Zoé"}},
    {"floor": ["7", "42"], "names": {"7": "Milo", "42": "Zoé"}},
])
def test_the_draft_does_not_start(kwargs):
    async def scenario():
        rig = Rig()
        rig.offer(**kwargs)
        await settle()
        assert not rig.drafts.alive and rig.streams == [] and rig.pending == {}
        assert "d1" in rig.drafts.ignored  # son context.ready n'est pas une anomalie
        assert rig.warmer.events == []

    run(scenario())


def test_the_draft_does_not_start_when_disabled_or_when_the_slot_is_taken():
    async def scenario():
        rig = Rig(enabled=False)
        rig.offer()
        assert not rig.drafts.alive and "d1" in rig.drafts.ignored

        rig = Rig()
        async with rig.semaphore:  # lobe.topic.generate
            rig.offer()
            assert not rig.drafts.alive

        # La préchauffe tient le slot : le brouillon l'annule et attend qu'elle le rende.
        await rig.semaphore.acquire()
        rig.warmer.holds_slot = True
        rig.offer()
        assert rig.drafts.alive and rig.warmer.events == ["cancel"]
        await settle()
        assert rig.streams == []
        rig.semaphore.release()
        rig.pending["d1"].set_result({"history": []})
        await settle()
        assert len(rig.streams) == 1
        rig.final(prompt="autre")
        await settle()
        assert rig.semaphore.balanced()

    run(scenario())


def test_the_speaker_of_the_draft_does_not_block_it():
    assert not other_speaker_has_floor({"7"}, {"7": "Milo"}, "Milo: salut")
    assert not other_speaker_has_floor({""}, {}, "salut")  # micro local
    assert not other_speaker_has_floor(set(), {}, "Milo: salut")
    assert other_speaker_has_floor({"42"}, {"42": "Zoé"}, "Milo: salut")
    assert other_speaker_has_floor({"99"}, {}, "Milo: salut")


@pytest.mark.parametrize("answers", [True, False], ids=["pendant le flux", "avant la réponse"])
def test_killing_a_draft_closes_the_http_connection(answers):
    """Avec la vraie interface et un faux llama-server : la connexion fermée libère son slot."""
    import json

    import httpx
    from openai import AsyncOpenAI

    from OpenAI.interface import OpenAIInterface

    async def scenario():
        received, hung_up = asyncio.Event(), asyncio.Event()

        async def server(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            length = next(int(line.split(b":")[1]) for line in head.split(b"\r\n")
                          if line.lower().startswith(b"content-length"))
            await reader.readexactly(length)
            if answers:
                chunk = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
                         "choices": [{"index": 0, "delta": {"content": "a"}, "finish_reason": None}]}
                event = f"data: {json.dumps(chunk)}\n\n".encode()
                writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n"
                             b"transfer-encoding: chunked\r\n\r\n"
                             + f"{len(event):x}\r\n".encode() + event + b"\r\n")
            received.set()
            await reader.read()  # rend b"" quand le client ferme
            hung_up.set()
            writer.close()

        listener = await asyncio.start_server(server, "127.0.0.1", 0)
        port = listener.sockets[0].getsockname()[1]
        interface = OpenAIInterface.__new__(OpenAIInterface)
        interface.openai_client = AsyncOpenAI(base_url=f"http://127.0.0.1:{port}/v1", api_key="x",
                                              http_client=httpx.AsyncClient(trust_env=False))
        rig = Rig()
        rig.drafts.open_stream = lambda messages: interface.get_stream(messages, "m", [], 0.1, 0.9, "none")
        await rig.start()
        await asyncio.wait_for(received.wait(), 5)
        if answers:
            while not rig.drafts.current.first.chunks:
                await asyncio.sleep(0.01)
            assert rig.drafts.current.first.chunks[0].choices[0].delta.content == "a"
        rig.final(prompt="autre")
        await asyncio.wait_for(hung_up.wait(), 5)
        await settle()
        assert rig.semaphore.balanced()
        await interface.openai_client.close()
        listener.close()

    run(scenario())
