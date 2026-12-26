"""La soundboard sans bus, sans GPU et sans carte son : de vrais fichiers audio dans un dossier
temporaire. Les vrais sons ne sont pas dans le dépôt."""

import os
import sys

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from audio import encode_wav_b64
from soundboard import LIPSYNC_RATE, MAX_SECONDS, PEAK, TARGET_RMS, Soundboard, parse

RATE = 44100


def tone(seconds, amplitude, rate=RATE):
    t = np.arange(int(seconds * rate)) / rate
    return (amplitude * np.sin(2 * np.pi * 440 * t)).astype(np.float32)


@pytest.fixture
def board(tmp_path):
    sounds = tmp_path / "sounds"
    sounds.mkdir()
    sf.write(sounds / "fort.wav", tone(1, 0.99), RATE)
    sf.write(sounds / "faible.wav", np.stack([tone(1, 0.02, 48000)] * 2, axis=1), 48000)
    config = tmp_path / "SOUNDBOARD.toml"

    def write(text):
        config.write_text(text, encoding="utf-8")
        # Deux écritures dans la même granularité de l'horloge ne doivent pas se confondre.
        write.stamp += 1_000_000_000
        os.utime(config, ns=(write.stamp, write.stamp))

    write.stamp = 1_700_000_000_000_000_000
    write('[[sound]]\nname = "fort"\nfile = "fort.wav"\ndescription = "un"\n'
          '[[sound]]\nname = "faible"\nfile = "faible.wav"\n')
    return Soundboard(str(config), str(sounds)), write, sounds


def names(board):
    return [s["name"] for s in board.state()["sounds"]]


def rms(samples):
    return float(np.sqrt(np.mean(samples ** 2)))


def test_the_state_carries_what_the_llm_reads(board):
    assert board[0].state() == {"sounds": [{"name": "fort", "description": "un"},
                                           {"name": "faible", "description": ""}]}


def test_an_edit_applies_without_a_restart(board):
    soundboard, write, _ = board
    assert names(soundboard) == ["fort", "faible"]
    write('[[sound]]\nname = "fort"\nfile = "fort.wav"\nenabled = false\n'
          '[[sound]]\nname = "faible"\nfile = "faible.wav"\n')
    assert names(soundboard) == ["faible"]
    assert soundboard.clip("fort", RATE) is None  # coupé : le lobe_frontal peut avoir du retard
    write('enabled = false\n[[sound]]\nname = "faible"\nfile = "faible.wav"\n')
    assert names(soundboard) == []


@pytest.mark.parametrize("broken", [
    '[[sound]]\nname = "x"\n',
    '[[sound]\n',
    '[[sound]]\nname = "x"\nfile = "fort.wav"\nvolume = "fort"\n',
    '[[sound]]\nname = "x"\nfile = "fort.wav"\n[[sound]]\nname = "x"\nfile = "faible.wav"\n',
])
def test_a_broken_edit_keeps_the_previous_sounds(board, capsys, broken):
    soundboard, write, _ = board
    names(soundboard)
    write(broken)
    assert names(soundboard) == names(soundboard) == ["fort", "faible"]
    assert capsys.readouterr().out.count("illisible") == 1


def test_a_sound_with_no_file_is_not_announced(board):
    soundboard, _, sounds = board
    (sounds / "fort.wav").unlink()
    assert names(soundboard) == ["faible"]
    assert soundboard.clip("fort", RATE) is None


def test_all_the_sounds_come_out_at_the_level_of_the_voice(board):
    soundboard, _, _ = board
    for name in ("fort", "faible"):
        clip = soundboard.clip(name, RATE)
        assert clip.dtype == np.float32 and clip.ndim == 1
        assert abs(clip.size - RATE) <= 1  # le 48 kHz stéréo est rééchantillonné en mono
        assert rms(clip) == pytest.approx(TARGET_RMS, rel=0.05)


def test_the_volume_applies_and_never_clips(board):
    soundboard, write, _ = board
    write('[[sound]]\nname = "bas"\nfile = "fort.wav"\nvolume = 0.5\n'
          '[[sound]]\nname = "haut"\nfile = "fort.wav"\nvolume = 50\n')
    assert rms(soundboard.clip("bas", RATE)) == pytest.approx(TARGET_RMS / 2, rel=0.05)
    assert np.abs(soundboard.clip("haut", RATE)).max() <= 1.0


def test_a_short_peak_limits_the_gain(board):
    soundboard, write, sounds = board
    spiky = tone(1, 0.01)
    spiky[100] = 1.0
    sf.write(sounds / "pic.wav", spiky, RATE)
    write('[[sound]]\nname = "pic"\nfile = "pic.wav"\n')
    assert np.abs(soundboard.clip("pic", RATE)).max() <= PEAK + 1e-3


def test_a_long_or_silent_file_is_safe(board):
    soundboard, write, sounds = board
    sf.write(sounds / "long.wav", tone(MAX_SECONDS + 5, 0.1, 8000), 8000)
    sf.write(sounds / "muet.wav", np.zeros(RATE), RATE)
    write('[[sound]]\nname = "long"\nfile = "long.wav"\n[[sound]]\nname = "muet"\nfile = "muet.wav"\n')
    assert soundboard.clip("long", 16000).size == MAX_SECONDS * 16000
    assert not soundboard.clip("muet", RATE).any()


def test_the_file_of_the_repository_is_valid_and_has_skype():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "SOUNDBOARD.toml")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    # L'opérateur coupe des sons depuis la console : le test ne dépend pas des interrupteurs.
    assert "skype" in parse(text.replace("enabled = false", "enabled = true"), "sounds")


def test_every_local_sound_decodes_and_fits_in_a_nats_message():
    """Sur la machine de l'opérateur : attrape un fichier ajouté que libsndfile ne lit pas."""
    soundboard = Soundboard()
    sounds = soundboard.sounds()
    if not sounds:
        pytest.skip("aucun son local : le dossier sounds/ n'est pas dans le dépôt")
    for name in sounds:
        assert rms(soundboard.clip(name, RATE)) > 0.005, name
        wav = encode_wav_b64(soundboard.clip(name, LIPSYNC_RATE), LIPSYNC_RATE)
        assert 0 < len(wav) < 1_000_000, name
