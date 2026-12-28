import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.turn_queue import apply_voice_activity, is_for_turn, last_word_arrived, take_latest, voice_active


def msg(name, source=None, stale=False):
    return {"prompt": name, "source": source, "_stale": stale}


def test_the_last_user_message_wins_and_the_others_go_to_memory():
    a, b, c = msg("A"), msg("B"), msg("C")
    assert take_latest([a, b, c]) == ([a, b], c)


def test_a_single_message_is_answered():
    a = msg("A")
    assert take_latest([a]) == ([], a)


def test_a_user_message_wins_over_a_later_proactive_prompt():
    user, proactive = msg("A"), msg("ennui", source="proactive")
    assert take_latest([user, proactive]) == ([], user)


def test_a_proactive_prompt_never_goes_to_memory_as_skipped():
    proactive, user = msg("ennui", source="proactive"), msg("A")
    assert take_latest([proactive, user]) == ([], user)


def test_a_fresh_proactive_prompt_alone_is_answered():
    proactive = msg("ennui", source="proactive")
    assert take_latest([proactive]) == ([], proactive)


def test_a_proactive_prompt_that_waited_is_dropped():
    # Un tour a eu lieu pendant l'attente : l'ennui ne tient plus.
    assert take_latest([msg("ennui", source="proactive", stale=True)]) == ([], None)


def test_speech_events_match_the_turn_by_correlation_id():
    assert is_for_turn({"correlation_id": "c1"}, "c1")
    assert not is_for_turn({"correlation_id": "c0"}, "c1")
    assert is_for_turn({}, "c1")


def test_the_voice_is_active_for_ten_minutes_after_a_speech_event():
    assert not voice_active(None, 1000.0)
    assert voice_active(1000.0, 1000.0)
    assert voice_active(1000.0, 1600.0)
    assert not voice_active(1000.0, 1600.1)


def test_the_floor_is_free_only_when_every_speaker_stopped():
    floor: dict[str, int] = {}
    apply_voice_activity(floor, {"speaker_id": "1", "speaker": "Feekgun", "speaking": True})
    apply_voice_activity(floor, {"speaker_id": "2", "speaker": "Vegeta", "speaking": True})
    apply_voice_activity(floor, {"speaker_id": "1", "speaker": "Feekgun", "speaking": False})
    assert floor == {"2": 1}
    apply_voice_activity(floor, {"speaker_id": "2", "speaker": "Vegeta", "speaking": False})
    apply_voice_activity(floor, {"speaker_id": "2", "speaker": "Vegeta", "speaking": False})  # fin en double
    assert floor == {}


def test_a_late_end_does_not_free_the_floor_of_the_next_turn():
    # La fin du tour 1 attend sa transcription : elle arrive après le début du tour 2.
    floor: dict[str, int] = {}
    taken = []
    for speaking in (True, True, False, False):
        apply_voice_activity(floor, {"speaker_id": "1", "speaker": "Milo", "speaking": speaking})
        taken.append(bool(floor))
    assert taken == [True, True, True, False]


def test_a_new_nickname_mid_sentence_keeps_the_same_speaker():
    floor: dict[str, int] = {}
    apply_voice_activity(floor, {"speaker_id": "1", "speaker": "Feekgun", "speaking": True})
    apply_voice_activity(floor, {"speaker_id": "1", "speaker": "Feek", "speaking": False})
    assert floor == {}


def test_the_local_microphone_counts_as_one_speaker():
    floor: dict[str, int] = {}
    apply_voice_activity(floor, {"speaking": True})
    assert floor == {"": 1}
    apply_voice_activity(floor, {"speaking": False})
    assert floor == {}


def voice(prompt, arrived, origin="voice", source=None):
    return {"prompt": prompt, "origin": origin, "source": source, "_arrived": arrived}


def test_the_floor_grace_ends_when_the_last_word_is_there():
    assert not last_word_arrived([], 100.0, "Milo")
    assert last_word_arrived([voice("Milo: salut", 100.001)], 100.0, "Milo")
    # La boucle a traité le message juste avant la fin de parole.
    assert last_word_arrived([voice("Milo: salut", 99.99)], 100.0, "Milo")
    assert last_word_arrived([voice("Milo said (voice):", 100.001)], 100.0, "Milo")
    assert last_word_arrived([voice("salut", 100.001)], 100.0, None)  # micro local


def test_the_floor_grace_stays_for_any_other_message():
    older = voice("Milo: avant", 98.0)
    other = voice("Zoé: coucou", 100.001)
    typed = voice("salut", 100.001, origin="text")
    boredom = voice("ennui", 100.001, source="proactive")
    assert not last_word_arrived([older, other, typed, boredom], 100.0, "Milo")
    assert not last_word_arrived([typed, boredom], 100.0, None)
