"""La préchauffe du cache : annulable, sans doublon, et fidèle au prochain prompt.
Sans NATS ni serveur : une fausse interface garde les corps qu'elle reçoit."""

import asyncio
import copy
import json
import sys
import time
from pathlib import Path

import httpx
import pytest
from openai import AsyncOpenAI

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from OpenAI.interface import OpenAIInterface  # noqa: E402
from src.cache_warmer import RECALL_SENTINEL, CacheWarmer, cut_before_recall  # noqa: E402
from src.prompt_builder import PromptBuilder  # noqa: E402

HISTORY = [
    {"role": "user", "content": "[2026-01-01 10:00:00] [vocal] Milo: salut"},
    {"role": "assistant", "content": "Salut !"},
]


class FakeInterface:
    chat_body = OpenAIInterface.chat_body
    _template_kwargs = staticmethod(OpenAIInterface._template_kwargs)

    def __init__(self, hang: bool = False, no_template: bool = False):
        self.calls = []
        self.hang = hang
        self.no_template = no_template
        self.started = asyncio.Event()
        self.cancelled = False

    async def apply_template(self, body):
        self.calls.append(("template", body))
        if self.no_template:
            raise RuntimeError("404")
        system = body["messages"][0]["content"]
        return "<|system|>" + system + "<|fin|>"

    async def prefill(self, prompt):
        self.calls.append(("prefill", prompt))
        return {}

    async def warm_chat(self, body):
        self.calls.append(("chat", body))
        self.started.set()
        if self.hang:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        return {}

    def of(self, kind):
        return [value for name, value in self.calls if name == kind]


@pytest.fixture
def builder(tmp_path):
    for name in ("PERSONA.md", "MEMORY.md", "USER.md"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    return PromptBuilder(str(tmp_path))


def make(interface, builder, history=HISTORY, is_idle=lambda: True, **kwargs):
    async def fetch():
        return {"history": copy.deepcopy(history), "context_summary": ""}

    return CacheWarmer(interface, builder, kwargs.pop("semaphore", asyncio.Semaphore(1)), fetch,
                       settings=lambda: ("modele", 0.1, 0.95, "none"), is_idle=is_idle, **kwargs)


async def done(warmer):
    await asyncio.wait([warmer._task])


def test_the_cut_is_just_before_the_recall_section(builder):
    system = builder.build_system_prompt(rag_results=RECALL_SENTINEL)
    cut = cut_before_recall("AVANT" + system)
    assert cut.endswith("</avatar>")
    # Sans rappel et avec rappel, le prompt réel commence par la coupe.
    assert ("AVANT" + builder.build_system_prompt()).startswith(cut)
    assert ("AVANT" + builder.build_system_prompt(rag_results="Milo aime le thé.")).startswith(cut)


def test_the_cut_keeps_the_mood_and_ignores_a_recall_written_in_a_config_file(builder, tmp_path):
    (tmp_path / "PERSONA.md").write_text("x\n\n  <recall>\ny", encoding="utf-8")
    builder.mood = {"emotion": "joie", "intensity": 0.5}
    builder._cache.clear()
    cut = cut_before_recall(builder.build_system_prompt(rag_results=RECALL_SENTINEL))
    assert cut.endswith("</mood>") and "y" in cut


def test_no_recall_section_gives_no_cut():
    assert cut_before_recall("un prompt sans rappel") is None


def test_the_two_stages(builder):
    async def run():
        interface = FakeInterface()
        warmer = make(interface, builder)
        warmer.schedule()
        await done(warmer)
        assert [name for name, _ in interface.calls] == ["template", "prefill", "chat"]
        assert interface.of("prefill")[0].endswith("</avatar>")
        assert RECALL_SENTINEL not in str(interface.of("chat")[0])
        assert interface.of("chat")[0]["chat_template_kwargs"] == {"enable_thinking": False}

    asyncio.run(run())


def test_the_warm_prompt_is_a_prefix_of_the_next_real_prompt(builder):
    async def run(history):
        interface = FakeInterface()
        warmer = make(interface, builder, history=history)
        warmer.schedule()
        await done(warmer)
        warm = interface.of("chat")[0]["messages"]
        real = builder.build("[vocal] Milo: ça va ?", [], None, copy.deepcopy(history), None, "")
        assert len(warm) == len(real)
        assert warm[:-1] == real[:-1]
        return warm[-1], real[-1]

    asyncio.run(run(HISTORY))
    # Après un silence, l'historique finit par un message utilisateur : les deux se compactent,
    # et l'ancien message reste en tête.
    warm, real = asyncio.run(run(HISTORY[:1]))
    assert warm["content"][0] == real["content"][0]


def test_the_arrival_of_a_message_cancels_the_warm_up_and_frees_the_slot(builder):
    async def run():
        semaphore = asyncio.Semaphore(1)
        interface = FakeInterface(hang=True)
        warmer = make(interface, builder, semaphore=semaphore)
        warmer.schedule()
        await interface.started.wait()
        warmer.cancel()
        await asyncio.wait_for(semaphore.acquire(), timeout=1.0)
        assert interface.cancelled

    asyncio.run(run())


def test_the_same_input_is_not_warmed_twice(builder):
    async def run():
        interface = FakeInterface()
        warmer = make(interface, builder)
        for _ in range(2):
            warmer.schedule()
            await done(warmer)
        assert len(interface.of("chat")) == 1
        warmer.invalidate()
        warmer.schedule()
        await done(warmer)
        assert len(interface.of("chat")) == 2

    asyncio.run(run())


def test_a_mood_change_with_no_rendered_change_does_nothing(builder):
    async def run():
        interface = FakeInterface()
        warmer = make(interface, builder)
        builder.mood = {"emotion": "joie", "intensity": 0.51}
        warmer.schedule()
        await done(warmer)
        first = warmer._task
        builder.mood = {"emotion": "joie", "intensity": 0.49}  # rendu « 0.5 » dans les deux cas
        warmer.prompt_changed()
        assert warmer._task is first
        builder.mood = {"emotion": "joie", "intensity": 0.3}
        warmer.prompt_changed()
        assert warmer._task is not first
        await done(warmer)
        assert len(interface.of("chat")) == 2

    asyncio.run(run())


def test_a_delayed_warm_up_sends_nothing_before_its_time(builder):
    async def run():
        fetched = []
        interface = FakeInterface()
        warmer = make(interface, builder)
        fetch = warmer.fetch_context

        async def timed_fetch():
            fetched.append(time.monotonic())
            return await fetch()

        warmer.fetch_context = timed_fetch
        start = time.monotonic()
        warmer.schedule(0.1)
        await done(warmer)
        assert fetched[0] - start >= 0.09
        assert len(interface.of("chat")) == 1

    asyncio.run(run())


def test_a_message_cancels_a_waiting_warm_up_at_once(builder):
    async def run():
        interface = FakeInterface()
        warmer = make(interface, builder)
        warmer.schedule(60)
        await asyncio.sleep(0)
        warmer.cancel()
        await asyncio.wait_for(done(warmer), timeout=1.0)
        assert warmer._task.cancelled() and interface.calls == []

    asyncio.run(run())


def test_a_warm_up_with_no_delay_keeps_the_end_time_of_the_waiting_one(builder):
    async def run():
        interface = FakeInterface()
        warmer = make(interface, builder)
        start = time.monotonic()
        warmer.schedule(0.1)
        await asyncio.sleep(0.02)
        first = warmer._task
        warmer.schedule()
        assert warmer._task is not first
        await asyncio.sleep(0.02)
        assert interface.calls == []
        await done(warmer)
        assert time.monotonic() - start >= 0.09
        assert len(interface.of("chat")) == 1

    asyncio.run(run())


@pytest.mark.parametrize("kwargs", [{"is_idle": lambda: False}, {"enabled": False}])
def test_nothing_starts_during_a_turn_or_when_disabled(builder, kwargs):
    async def run():
        interface = FakeInterface()
        warmer = make(interface, builder, **kwargs)
        warmer.schedule()
        assert warmer._task is None and interface.calls == []

    asyncio.run(run())


def test_a_busy_slot_is_left_alone(builder):
    async def run():
        semaphore = asyncio.Semaphore(1)
        await semaphore.acquire()
        interface = FakeInterface()
        warmer = make(interface, builder, semaphore=semaphore)
        warmer.schedule()
        await done(warmer)
        assert interface.calls == []

    asyncio.run(run())


def test_an_old_server_still_gets_stage_b_and_a_dead_server_raises_nothing(builder):
    async def run():
        interface = FakeInterface(no_template=True)
        warmer = make(interface, builder)
        warmer.schedule()
        await done(warmer)
        assert len(interface.of("chat")) == 1

        async def refused(body):
            raise ConnectionError("serveur absent")

        interface.warm_chat = refused
        warmer.invalidate()
        warmer.schedule()
        await done(warmer)
        assert warmer._task.exception() is None

    asyncio.run(run())


@pytest.mark.parametrize("effort", ["none", "high", "default"])
def test_the_warm_body_is_the_body_that_get_stream_sends(builder, effort):
    async def run():
        sent = []

        def handle(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, content=b"data: [DONE]\n\n", headers={"content-type": "text/event-stream"})

        interface = OpenAIInterface()
        interface.openai_client = AsyncOpenAI(
            base_url="http://test/v1", api_key="x",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        messages = builder.build("salut")
        await interface.get_stream(messages, "modele", builder.tools_schema, 0.1, 0.95, effort)
        body = interface.chat_body(messages, "modele", builder.tools_schema, 0.1, 0.95, effort)
        assert sent[0] == {**body, "stream": True}

    asyncio.run(run())
