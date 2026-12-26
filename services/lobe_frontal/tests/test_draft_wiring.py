"""Le tour brouillon dans main.py : le vrai main() avec un faux bus, un faux LLM et une fausse TUI.
Aucun .env lu, aucune connexion, rien écrit dans lobe_frontal.log."""

import asyncio
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def lobe(monkeypatch, tmp_path):
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)
    with monkeypatch.context() as patch:
        patch.setattr(logging, "FileHandler", lambda *a, **k: logging.NullHandler())
        patch.setattr(logging, "basicConfig", lambda *a, **k: None)
        import main
    for handler in list(main.logger.handlers):
        main.logger.removeHandler(handler)  # le relais vers la vraie TUI
    for name in ("PERSONA.md", "MEMORY.md", "USER.md"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    monkeypatch.setattr(main, "prompt_builder", main.PromptBuilder(str(tmp_path)))
    monkeypatch.setattr(main, "tui_app", Tui())
    monkeypatch.setattr(main, "interface", Llm())
    monkeypatch.setattr(main, "LLM_CACHE_WARMUP", False)
    monkeypatch.setattr(main, "LLM_DRAFT_TURNS", True)
    monkeypatch.setattr(main, "BROADCAST_OUTPUT", False)
    monkeypatch.setattr(main, "DESTINATIONS", {})
    return main


class Tui:
    current_effort = "none"

    def __init__(self):
        self.output = []
        self.stop = None

    def append_output(self, text):
        if text:
            self.output.append(text)

    def update_messages(self, messages):
        pass

    def set_effort_options(self, options, initial):
        pass

    def set_disconnected(self, detail=""):
        pass

    def alert(self, message, severity="warning"):
        pass

    async def run_async(self):
        await self.stop.wait()


def chunk(content=None, tool=None, finish=None):
    calls = None
    if tool:
        calls = [SimpleNamespace(index=0, id="t1", function=SimpleNamespace(name=tool[0], arguments=tool[1]))]
    delta = SimpleNamespace(content=content, tool_calls=calls, reasoning_content=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish)])


def text(*tokens):
    return [chunk(content=t) for t in tokens] + [chunk(finish="stop"), None]


class Stream:
    def __init__(self, log, number, items):
        self.log, self.number = log, number
        self.queue = asyncio.Queue()
        self.closed = False
        for item in items:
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
        if not self.closed:
            self.closed = True
            self.log.append(f"close-{self.number}")


class Llm:
    """Chaque appel de get_stream prend le script suivant."""

    def __init__(self):
        self.scripts: list[list] = []
        self.streams: list[Stream] = []
        self.requests: list[tuple] = []
        self.log: list[str] = []

    async def get_models(self):
        return []

    async def get_model_details(self, model):
        return {"supported_reasoning_efforts": ["none"]}

    async def get_stream(self, messages, *args):
        number = len(self.streams)
        self.log.append(f"open-{number}")
        self.requests.append((json.loads(json.dumps(messages)), args))
        items = self.scripts.pop(0) if self.scripts else []
        self.streams.append(Stream(self.log, number, items))
        return self.streams[-1]


class Bus:
    def __init__(self):
        self.callbacks = {}
        self.published: list[tuple[str, dict]] = []

    async def subscribe(self, subject, queue=None, cb=None):
        self.callbacks[subject] = cb

    async def publish(self, subject, data):
        self.published.append((subject, json.loads(data)))

    async def request(self, subject, data, timeout=None):
        await self.publish(subject, data)
        return SimpleNamespace(data=b"{}")

    async def emit(self, subject, payload):
        await self.callbacks[subject](SimpleNamespace(data=json.dumps(payload).encode()))
        await settle()

    def of(self, subject):
        return [payload for name, payload in self.published if name == subject]


async def settle():
    for _ in range(50):
        await asyncio.sleep(0)


def play(main, monkeypatch, scenario):
    async def run():
        bus = Bus()

        async def connect(*args, **kwargs):
            return bus

        monkeypatch.setattr(main.nats, "connect", connect)
        monkeypatch.setattr(main, "INFERENCE_SEMAPHORE", asyncio.Semaphore(1))
        main.tui_app.stop = asyncio.Event()
        service = asyncio.create_task(main.main())
        await settle()
        try:
            await scenario(bus, main.interface)
            assert main.INFERENCE_SEMAPHORE._value == 1  # libéré une fois, pas deux
        finally:
            main.tui_app.stop.set()
            await service

    asyncio.run(run())


def message(corr, prompt="Milo: salut"):
    return {"prompt": prompt, "correlation_id": corr, "channel": "voice", "origin": "voice",
            "images": [], "audio": None, "source": None}


async def draft(bus, corr="d1", prompt="Milo: salut"):
    await bus.emit("cortex.prompt.draft", {"prompt": prompt, "correlation_id": corr,
                                           "channel": "voice", "origin": "voice"})
    await bus.emit("hippocampe.context.ready", {"correlation_id": corr, "history": [], "rag_results": ""})


def fragments(bus):
    return [(f["sequence"], f["text"], f["is_last"]) for f in bus.of("lobe.fragment_stream")]


def history(bus):
    return [(h["role"], h["content"]) for h in bus.of("hippocampe.history.add")]


def test_a_draft_has_no_effect_before_its_adoption(lobe, monkeypatch, caplog):
    async def scenario(bus, llm):
        llm.scripts = [text("Salut ", "Milo.", " Ça va", " ?")]
        await draft(bus)
        assert llm.log == ["open-0", "close-0"]  # la réponse est déjà là
        assert bus.published == [] and lobe.tui_app.output == []

        await bus.emit("cortex.prompt", message("f1"))
        assert fragments(bus) == [(0, "Salut Milo.", False), (1, "Ça va ?", False), (2, "", True)]
        assert {f["correlation_id"] for f in bus.of("lobe.fragment_stream")} == {"f1"}
        assert history(bus) == [("user", "[vocal] Milo: salut"), ("assistant", "Salut Milo. Ça va ?")]
        assert len(llm.streams) == 1 and lobe.tui_app.output

        # Le contexte du message final arrive après : attendu, pas une anomalie.
        await bus.emit("hippocampe.context.ready", {"correlation_id": "f1", "history": []})
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert "brouillon adopté" in caplog.text

    with caplog.at_level(logging.INFO):
        play(lobe, monkeypatch, scenario)


def test_the_draft_request_is_the_request_of_a_normal_turn(lobe, monkeypatch):
    requests = []

    async def with_draft(bus, llm):
        llm.scripts = [text("Oui.")]
        await draft(bus)
        requests.append(llm.requests[0])

    async def without_draft(bus, llm):
        llm.scripts = [text("Oui.")]
        await bus.emit("cortex.prompt", message("f1"))
        await bus.emit("hippocampe.context.ready", {"correlation_id": "f1", "history": [], "rag_results": ""})
        requests.append(llm.requests[0])

    # Le slot reste au brouillon à la fin du premier scénario : on le rend par un autre prompt.
    async def with_draft_then_cancel(bus, llm):
        await with_draft(bus, llm)
        llm.scripts.append(text("Non."))
        await bus.emit("cortex.prompt", message("x", "autre"))
        await bus.emit("hippocampe.context.ready", {"correlation_id": "x", "history": []})

    monkeypatch.setattr(lobe.prompt_builder, "build", _fixed_clock(lobe.prompt_builder.build))
    play(lobe, monkeypatch, with_draft_then_cancel)
    monkeypatch.setattr(lobe, "interface", Llm())
    play(lobe, monkeypatch, without_draft)
    assert requests[0] == requests[1]


def _fixed_clock(build):
    return lambda *args, **kwargs: build(*args, now_ms=1_700_000_000_000)


def test_the_cut_into_fragments_is_the_one_of_a_live_stream(lobe, monkeypatch):
    tokens = ["A.", " B! C", "? ", "D", ".\n", "E"]
    results = []

    async def live(bus, llm):
        llm.scripts = [[]]
        await bus.emit("cortex.prompt", message("f1"))
        await bus.emit("hippocampe.context.ready", {"correlation_id": "f1", "history": []})
        for item in text(*tokens):
            llm.streams[0].queue.put_nowait(item)
            await settle()
        results.append(fragments(bus))

    async def buffered(bus, llm):
        llm.scripts = [text(*tokens)]
        await draft(bus)
        await bus.emit("cortex.prompt", message("f1"))
        results.append(fragments(bus))

    play(lobe, monkeypatch, live)
    monkeypatch.setattr(lobe, "interface", Llm())
    play(lobe, monkeypatch, buffered)
    assert results[0] == results[1] and len(results[0]) > 3


def test_a_tool_call_of_a_draft_runs_only_after_the_adoption(lobe, monkeypatch):
    moods = []

    async def set_mood(**kwargs):
        moods.append(kwargs)
        return "Mood updated."

    monkeypatch.setitem(lobe.available_functions, "set_mood", set_mood)

    async def scenario(bus, llm):
        llm.scripts = [[chunk(tool=("set_mood", '{"emotion": "joie", "intensity": 1}'), finish="tool_calls"), None],
                       text("Youpi !")]
        await draft(bus)
        assert moods == [] and bus.published == [] and lobe.tui_app.output == []
        await bus.emit("cortex.prompt", message("f1"))
        assert moods == [{"emotion": "joie", "intensity": 1}]
        assert llm.log == ["open-0", "close-0", "open-1"]
        assert llm.requests[1][0][-1]["role"] == "tool"
        assert fragments(bus)[0] == (0, "Youpi !", False)

    play(lobe, monkeypatch, scenario)


def test_a_wrong_draft_is_closed_before_the_normal_turn_starts(lobe, monkeypatch):
    async def scenario(bus, llm):
        llm.scripts = [[], text("Bien.")]  # le brouillon génère encore
        await draft(bus)
        await bus.emit("cortex.prompt", message("f1", "Milo: salut toi"))
        assert llm.log == ["open-0", "close-0"]
        await bus.emit("hippocampe.context.ready", {"correlation_id": "f1", "history": []})
        assert llm.log == ["open-0", "close-0", "open-1"]
        assert fragments(bus)[0] == (0, "Bien.", False)

    play(lobe, monkeypatch, scenario)


def test_a_stream_error_before_the_adoption_gives_a_normal_turn(lobe, monkeypatch):
    async def scenario(bus, llm):
        llm.scripts = [[RuntimeError("503")], text("Bien.")]
        await draft(bus)
        assert bus.published == []
        await bus.emit("cortex.prompt", message("f1"))
        await bus.emit("hippocampe.context.ready", {"correlation_id": "f1", "history": []})
        assert fragments(bus)[0] == (0, "Bien.", False)

    play(lobe, monkeypatch, scenario)


def test_a_stream_error_after_the_adoption_takes_the_usual_path(lobe, monkeypatch):
    async def scenario(bus, llm):
        llm.scripts = [[chunk("Alors.")]]
        await draft(bus)
        await bus.emit("cortex.prompt", message("f1"))
        llm.streams[0].queue.put_nowait(RuntimeError("coupé"))
        await settle()
        assert fragments(bus) == [(0, "Alors.", False), (1, "Erreur.", True)]
        assert len(llm.streams) == 1

    play(lobe, monkeypatch, scenario)


def test_a_disabled_draft_turn_does_nothing(lobe, monkeypatch, caplog):
    monkeypatch.setattr(lobe, "LLM_DRAFT_TURNS", False)

    async def scenario(bus, llm):
        await draft(bus)
        assert llm.streams == [] and bus.published == []
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    play(lobe, monkeypatch, scenario)
