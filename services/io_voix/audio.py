"""Cœur pur de la mise en file et de l'encodage audio (sans I/O NATS/sounddevice/GPU)."""

import base64
import io
from typing import NamedTuple

import numpy as np
import soundfile as sf

EMPTY = np.zeros(0, dtype=np.float32)


class AudioChunk(NamedTuple):
    """Une tranche d'un fragment, dans l'ordre de lecture.

    `first` et `final` bornent le fragment : ils portent `io.voice.speak.start` et
    `io.voice.speak.end`, qui encadrent la lecture entière et non chaque tranche.
    Le chunk final est vide — il ne sert qu'à publier la fin une fois le son écoulé.
    """

    samples: np.ndarray
    sequence: int
    text: str
    is_last: bool
    first: bool
    final: bool
    correlation_id: str = ""


def queue_fragment(chunks, sequence: int, text: str, is_last: bool, put, correlation_id: str = "") -> list:
    """Met en file les tranches d'un fragment au fur et à mesure, bornées start/end.

    `put` est appelé dès qu'une tranche est prête, donc la carte son commence à jouer
    avant que la synthèse du fragment soit finie. Rend les tranches émises, que
    l'appelant concatène pour publier le WAV complet sur NATS.
    """
    pieces = []
    try:
        for chunk in chunks:
            put(AudioChunk(chunk, sequence, text, is_last, not pieces, False, correlation_id))
            pieces.append(chunk)
    finally:
        # Le marqueur de fin part même si la synthèse casse en cours de route. Sinon
        # `io.voice.speak.end` manquerait, et le benchmark attendrait un événement qui
        # n'arrive jamais.
        put(AudioChunk(EMPTY, sequence, text, is_last, not pieces, True, correlation_id))
    return pieces


def encode_wav_b64(samples, sample_rate: int) -> str:
    """Encode un tableau de samples float32 mono en WAV base64, pour publication NATS.

    Un tableau vide donne une chaîne vide : le dernier fragment d'une réponse est souvent
    vide, et il doit quand même partir sur `io.voice.speak.audio`, sinon le lecteur
    (io_discord) ne sait jamais que la réponse est finie.
    """
    if samples.size == 0:
        return ""
    buf = io.BytesIO()
    sf.write(buf, samples, sample_rate, format="WAV")
    return base64.b64encode(buf.getvalue()).decode()


def chunk_messages(sample_rate: int, publish):
    """Rend le `put` d'UN fragment qui traduit chaque `AudioChunk` en payload
    `io.voice.speak.chunk`, numéroté depuis 0. `publish` doit garder l'ordre des appels.

    Le marqueur de fin (`final`) porte un `pcm` vide.
    """
    index = 0

    def put(item: AudioChunk) -> None:
        nonlocal index
        pcm = np.clip(item.samples * 32767.0, -32768, 32767).astype("<i2").tobytes()
        publish({
            "sequence": item.sequence, "chunk": index, "pcm": base64.b64encode(pcm).decode(),
            "sample_rate": sample_rate, "is_final": item.final, "is_last": item.is_last,
            "text": item.text, "correlation_id": item.correlation_id,
        })
        index += 1

    return put
