import base64
import io
import os
import re
import sys

import numpy as np
import soundfile as sf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from audio import EMPTY, AudioChunk, chunk_messages, encode_wav_b64, queue_fragment

SERVICE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_encode_wav_b64_round_trips_through_soundfile():
    samples = np.array([0.0, 0.5, -0.5, 1.0, -1.0], dtype=np.float32)

    encoded = encode_wav_b64(samples, 44100)
    decoded, sample_rate = sf.read(io.BytesIO(base64.b64decode(encoded)), dtype="float32")

    assert sample_rate == 44100
    np.testing.assert_allclose(decoded, samples, atol=1e-3)


def test_encode_wav_b64_returns_valid_base64():
    samples = np.zeros(100, dtype=np.float32)
    encoded = encode_wav_b64(samples, 44100)
    assert base64.b64decode(encoded)  # doesn't raise


def test_playback_rate_comes_from_the_model_not_a_literal():
    """La fréquence de lecture doit venir du modèle, jamais d'une valeur recopiée.

    Une valeur en dur avait désaccordé la lecture de 9 % (22050 contre 24000) : voix
    grave et énoncés d'autant plus longs. Le modèle rend maintenant du 44,1 kHz, donc
    le même piège coûterait bien plus cher. `engine.py` lit `codec_sample_rate` dans la
    config et `main.py` se la fait passer en paramètre : ce test échoue si quelqu'un
    recode une fréquence à la main dans l'un ou l'autre.
    """
    engine_source = open(os.path.join(SERVICE_DIR, "engine.py"), encoding="utf-8").read()
    main_source = open(os.path.join(SERVICE_DIR, "main.py"), encoding="utf-8").read()

    assert "model.config.codec_sample_rate" in engine_source
    for source, name in ((engine_source, "engine.py"), (main_source, "main.py")):
        code = "\n".join(
            line for line in source.splitlines() if not line.lstrip().startswith("#")
        )
        for rate in ("44100", "22050", "24000", "48000"):
            assert not re.search(rf"\b{rate}\b", code), f"{rate} en dur dans {name}"


def _chunk(size):
    return np.full(size, 0.1, dtype=np.float32)


def test_queue_fragment_brackets_the_whole_fragment_once():
    """Un seul start et un seul end, quel que soit le nombre de tranches."""
    queued = []

    pieces = queue_fragment([_chunk(4), _chunk(8), _chunk(2)], 7, "salut", False, queued.append)

    assert len(pieces) == 3
    assert len(queued) == 4  # trois tranches + le marqueur de fin
    assert [item.first for item in queued] == [True, False, False, False]
    assert [item.final for item in queued] == [False, False, False, True]
    assert all(item.sequence == 7 and item.text == "salut" for item in queued)
    assert queued[-1].samples.size == 0


def test_queue_fragment_emits_chunks_before_the_stream_ends():
    """La mise en file doit être incrémentale : c'est tout l'intérêt du streaming.

    Si `queue_fragment` collectait d'abord toutes les tranches, le TTFA repartirait au
    niveau du fragment entier et l'on perdrait le gain mesuré (2215 ms -> 171 ms).
    """
    seen = []

    def stream():
        yield _chunk(4)
        # Au moment où la deuxième tranche est demandée, la première doit déjà être en
        # file, donc déjà jouable.
        assert len(seen) == 1
        yield _chunk(4)

    queue_fragment(stream(), 1, "x", False, seen.append)
    assert len(seen) == 3


def test_queue_fragment_still_closes_the_fragment_when_inference_fails():
    """Sans marqueur de fin, `io.voice.speak.end` manquerait et le benchmark bloquerait."""
    queued = []

    def broken():
        yield _chunk(4)
        raise RuntimeError("CUDA out of memory")

    try:
        queue_fragment(broken(), 3, "x", True, queued.append)
    except RuntimeError:
        pass

    assert queued[-1].final is True
    assert queued[-1].is_last is True
    assert sum(item.first for item in queued) == 1


def test_queue_fragment_marks_an_empty_stream_as_both_ends():
    """Une synthèse qui ne rend rien doit quand même ouvrir et fermer le fragment."""
    queued = []

    pieces = queue_fragment(iter(()), 2, "", True, queued.append)

    assert pieces == []
    assert len(queued) == 1
    assert queued[0] == AudioChunk(queued[0].samples, 2, "", True, True, True)


def test_an_empty_last_fragment_still_gives_an_audio_message():
    """io_discord apprend la fin d'une réponse par ce message : sans lui, il ne publierait
    jamais `io.voice.speak.end`, et le lobe_frontal attendrait son plafond de 60 s."""
    assert encode_wav_b64(np.zeros(0, dtype=np.float32), 44100) == ""


def test_queue_fragment_carries_the_correlation_id_to_the_player():
    queued = []

    queue_fragment([_chunk(4)], 1, "x", True, queued.append, "corr-1")

    assert all(item.correlation_id == "corr-1" for item in queued)


def _pcm(payload):
    return np.frombuffer(base64.b64decode(payload["pcm"]), dtype="<i2")


def test_chunk_messages_keep_the_order_and_close_the_fragment():
    sent = []

    queue_fragment([_chunk(4), _chunk(8)], 2, "Salut.", True, chunk_messages(44100, sent.append), "c1")

    assert [p["chunk"] for p in sent] == [0, 1, 2]
    assert [len(_pcm(p)) for p in sent] == [4, 8, 0]
    assert [p["is_final"] for p in sent] == [False, False, True]
    assert all(
        (p["sequence"], p["is_last"], p["text"], p["correlation_id"], p["sample_rate"])
        == (2, True, "Salut.", "c1", 44100)
        for p in sent
    )


def test_chunk_messages_give_s16le_and_clip():
    sent = []
    samples = np.array([0.0, 0.5, -1.0, 1.5, -1.5], dtype=np.float32)

    chunk_messages(44100, sent.append)(AudioChunk(samples, 0, "x", False, True, False))

    assert _pcm(sent[0]).tolist() == [0, 16383, -32767, 32767, -32768]


def test_failed_synthesis_still_sends_the_closing_chunk():
    def broken():
        raise RuntimeError("CUDA out of memory")
        yield

    for is_last in (False, True):
        sent = []
        try:
            queue_fragment(broken(), 4, "x", is_last, chunk_messages(44100, sent.append))
        except RuntimeError:
            pass
        assert [(p["chunk"], p["pcm"], p["is_final"], p["is_last"]) for p in sent] == [(0, "", True, is_last)]


def test_an_empty_last_fragment_gives_one_closing_chunk():
    sent = []

    chunk_messages(44100, sent.append)(AudioChunk(EMPTY, 5, "", True, True, True, "c1"))

    assert [(p["pcm"], p["is_final"], p["is_last"]) for p in sent] == [("", True, True)]
