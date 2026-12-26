"""play_sound : l'outil suit l'annonce d'io_voix, et un son prend sa place dans le flux de
fragments. Le vrai main() avec le faux bus et le faux LLM de test_draft_wiring."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.cache_warmer import CacheWarmer  # noqa: E402
from src.prompt_builder import PromptBuilder  # noqa: E402
from test_draft_wiring import chunk, lobe, message, play, settle, text  # noqa: E402, F401

SOUNDS = [{"name": "skype", "description": "sonnerie Skype"}, {"name": "bruh", "description": "blasé"}]
STATE = "io.voice.soundboard.state"


def tool_names(builder):
    return [t["function"]["name"] for t in builder.tools_schema]


def calls(*tools):
    """Un pas du LLM qui appelle plusieurs outils à la fois."""
    items = [SimpleNamespace(index=i, id=f"t{i}", function=SimpleNamespace(name=name, arguments=json.dumps(args)))
             for i, (name, args) in enumerate(tools)]
    delta = SimpleNamespace(content=None, tool_calls=items, reasoning_content=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason="tool_calls")])


async def ask(bus, corr="f1", prompt="Milo: chante Skype", **more):
    await bus.emit("cortex.prompt", {**message(corr, prompt), **more})
    await bus.emit("hippocampe.context.ready", {"correlation_id": corr, "history": [], "rag_results": ""})


def stream(bus):
    return [(f["sequence"], f.get("sound") or f["text"], f["is_last"]) for f in bus.of("lobe.fragment_stream")]


def test_without_a_soundboard_the_prompt_is_the_old_one(tmp_path):
    builder = PromptBuilder(str(tmp_path))
    before = builder.tools_schema, builder.build_system_prompt()
    assert "play_sound" not in json.dumps(before)
    builder.sounds = SOUNDS
    tool = builder.tools_schema[-1]["function"]
    assert tool["name"] == "play_sound"
    assert tool["parameters"]["properties"]["name"]["enum"] == ["skype", "bruh"]
    assert "- skype : sonnerie Skype" in tool["description"]
    assert '<tool name="play_sound">' in builder.build_system_prompt()
    builder.sounds = []
    assert (builder.tools_schema, builder.build_system_prompt()) == before


def test_the_tool_lives_as_long_as_the_announcement(lobe, monkeypatch):  # noqa: F811
    monkeypatch.setattr(lobe, "SOUNDBOARD_TTL_SECONDS", 0.1)

    async def scenario(bus, llm):
        assert "play_sound" not in tool_names(lobe.prompt_builder)
        for _ in range(4):  # plus long que le TTL : chaque annonce le relance
            await bus.emit(STATE, {"sounds": SOUNDS})
            await asyncio.sleep(0.04)
            assert "play_sound" in tool_names(lobe.prompt_builder)
        await bus.emit(STATE, {"pas": "une annonce"})
        assert "play_sound" in tool_names(lobe.prompt_builder)
        await asyncio.sleep(0.15)  # io_voix arrêté
        assert "play_sound" not in tool_names(lobe.prompt_builder)

        await bus.emit(STATE, {"sounds": SOUNDS})
        await bus.emit(STATE, {"sounds": []})  # soundboard coupée dans SOUNDBOARD.toml
        assert "play_sound" not in tool_names(lobe.prompt_builder)

    play(lobe, monkeypatch, scenario)


def test_a_sound_keeps_its_place_between_the_sentences(lobe, monkeypatch):  # noqa: F811
    async def scenario(bus, llm):
        await bus.emit(STATE, {"sounds": SOUNDS})
        llm.scripts = [
            [chunk("Prêt ? Attends"), chunk(" je chante"), calls(("play_sound", {"name": "skype"})), None],
            text("Voilà."),
        ]
        await ask(bus)
        assert stream(bus) == [(0, "Prêt ?", False), (1, "Attends je chante", False),
                               (2, "skype", False), (3, "Voilà.", False), (4, "", True)]
        sound = bus.of("lobe.fragment_stream")[2]
        assert sound["text"] == "" and sound["correlation_id"] == "f1" and sound["channel"] == "voice"
        assert llm.requests[1][0][-1]["content"] == "Son « skype » joué dans le vocal."
        # Le tour suivant sait que la demande est servie.
        assert ("tool", "Son « skype » joué dans le vocal.") in [
            (h["role"], h["content"]) for h in bus.of("hippocampe.history.add")]

    play(lobe, monkeypatch, scenario)


def test_a_sound_alone_with_stay_silent_plays_in_any_order(lobe, monkeypatch):  # noqa: F811
    async def scenario(bus, llm):
        await bus.emit(STATE, {"sounds": SOUNDS})
        for corr, tools in (("a", ["play_sound", "stay_silent"]), ("b", ["stay_silent", "play_sound"])):
            bus.published.clear()
            args = {"play_sound": {"name": "skype"}, "stay_silent": {}}
            llm.scripts = [[calls(*((t, args[t]) for t in tools)), None]]
            await ask(bus, corr, channel="text", origin="text")
            assert stream(bus) == [(0, "skype", False), (1, "", True)]
            await settle()

    play(lobe, monkeypatch, scenario)


def test_an_unknown_sound_goes_back_to_the_llm_and_not_to_the_voice(lobe, monkeypatch):  # noqa: F811
    async def scenario(bus, llm):
        await bus.emit(STATE, {"sounds": SOUNDS})
        for corr, arguments in (("a", {"name": "msn"}), ("b", {}), ("c", ["skype"])):
            bus.published.clear()
            llm.scripts = [[calls(("play_sound", arguments)), None], text("Zut.")]
            await ask(bus, corr, channel="text", origin="text")
            assert stream(bus) == [(0, "Zut.", False), (1, "", True)]
            assert "skype, bruh" in llm.requests[-1][0][-1]["content"]

    play(lobe, monkeypatch, scenario)


def test_a_change_of_sounds_warms_the_cache_again(tmp_path):
    """La description d'un son ne se voit que dans les outils, pas dans le prompt système."""
    builder = PromptBuilder(str(tmp_path))
    builder.sounds = SOUNDS

    async def run():
        warmer = CacheWarmer(None, builder, asyncio.Semaphore(1), None,
                             settings=lambda: ("m", 0, 0, "none"), is_idle=lambda: True)
        warmer._seen = warmer._signature()
        warmer.prompt_changed()
        assert warmer._task is None
        builder.sounds = [{**SOUNDS[0], "description": "autre"}, SOUNDS[1]]
        warmer.prompt_changed()
        assert warmer._task is not None
        warmer.cancel()

    asyncio.run(run())
