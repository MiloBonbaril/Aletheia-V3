import base64
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from voice import (
    FRAME_BYTES,
    IDLE_FRAMES,
    MONO_TO_STEREO,
    STALL_FRAMES,
    SpeechStream,
    StreamResampler,
    build_recording_attachments,
    encode_voice_frame,
    format_recording_summary,
    pcm_to_mp3,
)


def fake_encoder(pcm: bytes) -> bytes:
    return b"mp3:" + bytes(pcm)


def test_build_recording_attachments_names_files_by_user_id():
    pcm_by_user = {111: b"aa", 222: b"bb"}

    result = build_recording_attachments(pcm_by_user, encoder=fake_encoder)

    assert [(name, f.read()) for name, f in result] == [
        ("111.mp3", b"mp3:aa"),
        ("222.mp3", b"mp3:bb"),
    ]


def test_build_recording_attachments_empty_when_nobody_spoke():
    assert build_recording_attachments({}) == []


def test_pcm_to_mp3_encodes_silence():
    # 0.1s of 48kHz s16le stereo silence through the real ffmpeg
    mp3 = pcm_to_mp3(b"\x00" * (48000 * 2 * 2 // 10))
    assert len(mp3) > 0


def test_format_recording_summary_lists_all_speakers():
    assert format_recording_summary([111, 222]) == "Recorded audio for: <@111>, <@222>."


def test_format_recording_summary_handles_no_speakers():
    assert format_recording_summary([]) == "No audio captured — did anyone speak?"


def test_encode_voice_frame_base64_encodes_pcm():
    assert encode_voice_frame(111, "Alice", b"\x01\x02") == {
        "speaker_id": "111",
        "speaker_name": "Alice",
        "pcm": "AQI=",
    }


RATE = 44100
START, END = "io.voice.speak.start", "io.voice.speak.end"


def tone(freq, seconds=0.5, amplitude=10000.0, rate=RATE):
    t = np.arange(int(seconds * rate)) / rate
    return np.rint(amplitude * np.sin(2 * np.pi * freq * t)).astype("<i2")


def resample(samples, sizes):
    """Passe `samples` au resampler par tranches de `sizes`, puis ferme."""
    resampler = StreamResampler(RATE)
    out, offset = bytearray(), 0
    for size in sizes:
        out += resampler.process(samples[offset : offset + size].tobytes())
        offset += size
    out += resampler.process(samples[offset:].tobytes(), last=True)
    return np.frombuffer(bytes(out), dtype="<i2")


def test_resampler_output_does_not_depend_on_the_chunk_joints():
    samples = tone(997) + tone(9001)

    whole = resample(samples, [])
    chunked = resample(samples, [1, 30, 147, 3000, 7, 4410])

    assert np.array_equal(whole, chunked)


def test_resampler_gives_48k_stereo_with_the_right_length():
    out = resample(tone(440, seconds=1.0), [8000])

    assert len(out) == 48000 * 2
    assert np.array_equal(out[0::2], out[1::2])


def test_resampler_keeps_tones_clean():
    """Ni alias ni image au-delà du bruit de quantification, jusqu'à 18 kHz."""
    for freq in (100, 1000, 10000, 18000):
        out = resample(tone(freq), [5000, 5000])[0::2].astype(float)
        t = np.arange(len(out)) / 48000
        ideal = MONO_TO_STEREO * 10000.0 * np.sin(2 * np.pi * freq * t)  # -3 dB, comme ffmpeg
        error = (out - ideal)[200:-200]
        assert np.sqrt(np.mean(error**2)) < 5.0, freq  # plus de 62 dB sous le signal


def chunk(index, samples=4410, *, sequence=0, final=False, last=False, cid="c1"):
    pcm = b"" if final or not samples else tone(440, samples / RATE).tobytes()
    return {
        "sequence": sequence, "chunk": index, "pcm": base64.b64encode(pcm).decode(),
        "sample_rate": RATE, "is_final": final, "is_last": last, "text": "Salut.",
        "correlation_id": cid,
    }


def make_stream():
    events = []
    return SpeechStream(lambda subject, event: events.append((subject, event["sequence"]))), events


def drain(stream, limit=10_000):
    frames = []
    while (frame := stream.read()) and len(frames) < limit:
        frames.append(frame)
    return frames


def test_stream_starts_on_first_audio_and_gives_full_frames():
    stream, events = make_stream()
    assert stream.feed(chunk(0))
    assert events == []  # rien n'est encore parti au lecteur

    frame = stream.read()

    assert len(frame) == FRAME_BYTES and any(frame)
    assert events == [(START, 0)]


def test_underrun_gives_silence_and_does_not_end():
    stream, events = make_stream()
    stream.feed(chunk(0))
    played = [stream.read() for _ in range(20)]  # 100 ms de son seulement

    assert all(len(frame) == FRAME_BYTES for frame in played)
    assert not any(played[-1])
    assert events == [(START, 0)]

    stream.feed(chunk(1))  # la suite arrive : la lecture reprend
    assert any(stream.read())


def test_final_fragment_drains_then_ends():
    stream, events = make_stream()
    stream.feed(chunk(0, last=True))
    stream.feed(chunk(1, final=True, last=True))

    frames = drain(stream)

    assert len(frames) == 5  # 100 ms
    assert all(len(frame) == FRAME_BYTES for frame in frames)
    assert events == [(START, 0), (END, 0)]
    assert stream.read() == b""


def test_fragments_chain_without_a_gap_and_in_order():
    stream, events = make_stream()
    stream.feed(chunk(0, 4000))
    stream.feed(chunk(1, final=True))
    stream.feed(chunk(0, 4000, sequence=1, last=True))
    stream.feed(chunk(1, sequence=1, final=True, last=True))

    frames = drain(stream)

    # 8000 échantillons à 44,1 kHz = 9 trames de 20 ms, sans remplissage entre les deux.
    assert len(frames) == 10
    assert events == [(START, 0), (END, 0), (START, 1), (END, 1)]


def test_stream_waits_for_the_next_fragment_then_gives_up():
    stream, events = make_stream()
    stream.feed(chunk(0))
    stream.feed(chunk(1, final=True))

    frames = drain(stream)

    assert len(frames) == 5 + IDLE_FRAMES
    assert events == [(START, 0), (END, 0)]
    assert not stream.feed(chunk(0, sequence=1))


def test_stalled_fragment_is_ended_and_its_late_chunks_are_absorbed():
    stream, events = make_stream()
    stream.feed(chunk(0, last=True))

    assert len(drain(stream)) <= 5 + STALL_FRAMES
    assert events == [(START, 0), (END, 0)]
    assert stream.feed(chunk(1, last=True))  # absorbée : pas de deuxième paire
    assert stream.feed(chunk(2, final=True, last=True))
    assert events == [(START, 0), (END, 0)]


def test_a_finished_answer_leaves_the_next_one_to_a_new_stream():
    stream, _ = make_stream()
    stream.feed(chunk(0, last=True))
    stream.feed(chunk(1, final=True, last=True))

    assert not stream.feed(chunk(0, cid="c2"))


def test_abort_never_loses_the_end():
    stream, events = make_stream()
    stream.feed(chunk(0))
    stream.read()
    stream.feed(chunk(1, final=True))
    stream.feed(chunk(0, sequence=1, last=True))

    stream.abort()
    stream.abort()

    assert events == [(START, 0), (END, 0), (START, 1), (END, 1)]
    assert stream.read() == b""


def test_an_empty_last_marker_gives_start_and_end():
    stream, events = make_stream()
    stream.feed(chunk(0, final=True, last=True))

    assert stream.silent
    stream.abort()

    assert events == [(START, 0), (END, 0)]


def test_a_failed_synthesis_in_the_middle_closes_its_fragment():
    stream, events = make_stream()
    stream.feed(chunk(0))
    stream.feed(chunk(1, final=True))  # io_voix ferme le fragment raté
    stream.feed(chunk(0, final=True, sequence=1, last=True))

    drain(stream)

    assert events == [(START, 0), (END, 0), (START, 1), (END, 1)]
