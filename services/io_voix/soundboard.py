"""La soundboard : les sons de `config/SOUNDBOARD.toml`, décodés et mis au niveau de la voix.

io_voix en est le seul propriétaire. Il annonce les sons activés sur `io.voice.soundboard.state` ;
le lobe_frontal n'offre l'outil `play_sound` que tant que cette annonce vit.
Voir docs/adr/0012-la-soundboard-appartient-a-io-voix.md.
"""

import math
import os
import tomllib
from typing import NamedTuple

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

HERE = os.path.dirname(os.path.abspath(__file__))
# Sous le plafond de 60 s que le lobe_frontal donne à une réponse, et sous la limite de 1 Mo de
# NATS pour le WAV de lip-sync (LIPSYNC_RATE).
MAX_SECONDS = 20
# Le WAV entier d'un son ne sert qu'à la bouche de l'avatar. À 44,1 kHz, 9 s dépassent 1 Mo.
LIPSYNC_RATE = 16000
# Le niveau de la voix de référence. Les mèmes du web vont de -30 à -8 dBFS.
TARGET_RMS = 10 ** (-18 / 20)
PEAK = 0.9


class Sound(NamedTuple):
    name: str
    path: str
    description: str
    volume: float


def parse(text: str, sounds_dir: str) -> dict[str, Sound]:
    """Les sons activés, par nom. Lève une ValueError qui nomme le bloc fautif."""
    raw = tomllib.loads(text)
    if not raw.get("enabled", True):
        return {}
    sounds: dict[str, Sound] = {}
    for index, entry in enumerate(raw.get("sound", []), 1):
        name, file = entry.get("name"), entry.get("file")
        volume = entry.get("volume", 1.0)
        if not (isinstance(name, str) and name and isinstance(file, str) and file):
            raise ValueError(f"son n° {index} : il faut un name et un file")
        if isinstance(volume, bool) or not isinstance(volume, (int, float)) or volume < 0:
            raise ValueError(f"son « {name} » : volume doit être un nombre positif")
        if name in sounds:
            raise ValueError(f"son « {name} » : deux blocs portent ce nom")
        if entry.get("enabled", True):
            sounds[name] = Sound(name, os.path.join(sounds_dir, file),
                                 str(entry.get("description", "")), float(volume))
    return sounds


def level(samples: np.ndarray, rate: int, volume: float) -> np.ndarray:
    """Ramène un son au niveau de la voix. Le niveau se mesure sur les tranches de 50 ms qui
    sonnent : un long silence final ne fait pas monter le reste."""
    width = max(1, rate // 20)
    blocks = [samples[i:i + width] for i in range(0, samples.size, width)]
    rms = np.array([math.sqrt(float(np.mean(b ** 2))) for b in blocks])
    if not rms.size or rms.max() == 0:
        return samples
    loud = rms[rms > rms.max() / 10]
    gain = min(TARGET_RMS / math.sqrt(float(np.mean(loud ** 2))), PEAK / float(np.abs(samples).max()))
    return np.clip(samples * gain * volume, -1.0, 1.0).astype(np.float32)


class Soundboard:
    def __init__(self, config: str | None = None, sounds_dir: str | None = None):
        self._config = config or os.path.join(HERE, "config", "SOUNDBOARD.toml")
        self._sounds_dir = sounds_dir or os.path.join(HERE, "sounds")
        self._stamp: int | None = None
        self._sounds: dict[str, Sound] = {}
        self._missing: set[str] = set()
        self._clips: dict[tuple, np.ndarray] = {}

    def sounds(self) -> dict[str, Sound]:
        """Les sons jouables maintenant : activés, et dont le fichier existe."""
        self._reload()
        missing = {s.path for s in self._sounds.values() if not os.path.isfile(s.path)}
        for path in sorted(missing - self._missing):
            print(f"⚠️ Soundboard : fichier absent, son ignoré : {path}")
        self._missing = missing
        return {name: s for name, s in self._sounds.items() if s.path not in missing}

    def _reload(self) -> None:
        try:
            stamp = os.stat(self._config).st_mtime_ns
        except OSError:
            self._stamp, self._sounds = None, {}
            return
        if stamp == self._stamp:
            return
        self._stamp = stamp  # une version fautive n'est signalée qu'une fois
        try:
            with open(self._config, encoding="utf-8") as f:
                self._sounds = parse(f.read(), self._sounds_dir)
        except (OSError, ValueError) as e:  # TOMLDecodeError est une ValueError
            print(f"⚠️ SOUNDBOARD.toml illisible, l'ancienne version reste active : {e}")
            return
        print(f"🎺 Soundboard : {', '.join(self._sounds) or 'coupée'}")

    def state(self) -> dict:
        """Le payload de `io.voice.soundboard.state`."""
        return {"sounds": [{"name": s.name, "description": s.description}
                           for s in self.sounds().values()]}

    def clip(self, name: str, rate: int) -> np.ndarray | None:
        """Le son en mono float32 à `rate`, ou None s'il n'est pas jouable."""
        sound = self.sounds().get(name)
        if sound is None:
            return None
        key = (sound.path, os.stat(sound.path).st_mtime_ns, sound.volume, rate)
        if key not in self._clips:
            with sf.SoundFile(sound.path) as f:
                samples = f.read(MAX_SECONDS * f.samplerate, dtype="float32", always_2d=True).mean(axis=1)
                g = math.gcd(f.samplerate, rate)
                samples = resample_poly(samples, rate // g, f.samplerate // g)
            # 20 ms de fondu : un fichier coupé en plein son, ici ou par son auteur, ferait un clic.
            fade = min(samples.size, rate // 50)
            if fade:
                samples[-fade:] *= np.linspace(1, 0, fade)
            self._clips[key] = level(samples, rate, sound.volume)
        return self._clips[key]
