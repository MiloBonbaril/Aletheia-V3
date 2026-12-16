import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import channels
from src.prompt_builder import PromptBuilder


def test_the_answer_goes_back_by_the_channel_of_the_message():
    assert channels.destination(channels.channel_of({"channel": "voice"}), False) == "voice"
    assert channels.destination(channels.channel_of({"channel": "text"}), False) == "text"


def test_broadcast_output_sends_every_answer_to_all_modules():
    assert channels.destination("text", True) == "broadcast"
    assert channels.destination("voice", True) == "broadcast"


def test_a_message_with_no_known_channel_goes_to_all_modules():
    assert channels.channel_of({}) is None
    assert channels.channel_of({"channel": "smoke"}) is None
    assert channels.destination(None, False) == "broadcast"


def test_a_broadcast_message_keeps_the_tag_of_its_origin():
    message = {"channel": "broadcast", "origin": "text"}
    assert channels.tag(channels.origin_of(message)) == "[écrit] "
    assert channels.destination(channels.channel_of(message), False) == "broadcast"
    assert channels.origin_of({"channel": "voice"}) == "voice"  # cortex sans origin


def test_only_a_text_answer_skips_the_voice():
    assert not channels.is_spoken("text")
    assert channels.is_spoken("voice")
    assert channels.is_spoken("broadcast")


def test_the_tag_follows_the_input_channel():
    assert channels.tag("voice") == "[vocal] "
    assert channels.tag("text") == "[écrit] "
    assert channels.tag("broadcast") == ""
    assert channels.tag(None) == ""


def test_the_tag_goes_after_the_time_stamp_and_into_the_history(tmp_path):
    builder = PromptBuilder(str(tmp_path))
    prompt = channels.tag("voice") + "Milo: salut"
    messages = builder.build(prompt, now_ms=1_700_000_000_000)
    assert messages[-1]["content"].endswith("] [vocal] Milo: salut")
    assert builder.build_user_content_for_db(prompt) == "[vocal] Milo: salut"


def test_the_system_prompt_explains_both_tags(tmp_path):
    system = PromptBuilder(str(tmp_path)).build_system_prompt()
    assert "<channels>" in system
    for label in channels.TAGS.values():
        assert label in system
