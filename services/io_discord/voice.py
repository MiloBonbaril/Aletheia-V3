"""Cœur pur de la logique d'enregistrement vocal (sans I/O Discord), testable sans discord.py."""

import base64
import io
import math
import subprocess
import threading
from collections import deque

import numpy as np
from scipy.signal import firwin, upfirdn

# Ce que discord.py attend d'un `AudioSource` PCM : 20 ms de 48 kHz s16le stéréo.
DISCORD_RATE = 48000
FRAME_BYTES = 3840
# Passage mono -> stéréo à -3 dB, comme ffmpeg le faisait : même volume dans le salon.
MONO_TO_STEREO = math.sqrt(0.5)
# En trames de 20 ms, comptées à la lecture. Entre deux fragments d'une réponse, la source
# reste ouverte (silence) au plus 2 s : le fragment suivant s'enchaîne sans relancer le
# lecteur. Un fragment ouvert qui ne reçoit plus rien pendant 10 s est abandonné.
IDLE_FRAMES = 100
STALL_FRAMES = 500


def pcm_to_mp3(pcm: bytes, sample_rate: int = 48000, channels: int = 2) -> bytes:
    """Encode du PCM s16le en MP3 via ffmpeg."""
    return subprocess.run(
        [
            "ffmpeg", "-f", "s16le", "-ar", str(sample_rate), "-ac", str(channels),
            "-i", "pipe:0", "-f", "mp3", "pipe:1",
        ],
        input=bytes(pcm),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
    ).stdout


def build_recording_attachments(pcm_by_user: dict, encoder=pcm_to_mp3) -> list[tuple[str, object]]:
    """Construit les paires (nom_de_fichier, objet_fichier) à uploader depuis le PCM par utilisateur."""
    return [
        (f"{user_id}.mp3", io.BytesIO(encoder(pcm)))
        for user_id, pcm in pcm_by_user.items()
    ]


def format_recording_summary(user_ids) -> str:
    """Message récapitulatif listant les locuteurs enregistrés, ou l'absence de capture."""
    mentions = [f"<@{user_id}>" for user_id in user_ids]
    if not mentions:
        return "No audio captured — did anyone speak?"
    return f"Recorded audio for: {', '.join(mentions)}."


def encode_voice_frame(speaker_id: int, speaker_name: str, pcm: bytes) -> dict:
    """Construit le payload `io.discord.voice.frame` pour un chunk de PCM d'un locuteur."""
    return {
        "speaker_id": str(speaker_id),
        "speaker_name": speaker_name,
        "pcm": base64.b64encode(bytes(pcm)).decode(),
    }


def speak_events(payload: dict) -> tuple[dict, dict]:
    """Les payloads `io.voice.speak.start` et `.end` d'un fragment que io_discord joue.

    C'est le processus qui joue le son qui les publie : en mode Discord, io_voix est muet,
    donc seul io_discord sait quand Aletheia commence et finit de parler.
    """
    common = {
        "sequence": payload.get("sequence", 0),
        "is_last": payload.get("is_last", False),
        "correlation_id": payload.get("correlation_id", ""),
    }
    return {**common, "text": payload.get("text", "")}, common


class StreamResampler:
    """PCM s16le mono à `rate_in` vers 48 kHz stéréo, tranche après tranche.

    Filtre polyphase (sinc fenêtrée Kaiser) avec l'historique gardé d'une tranche à
    l'autre : la sortie est la même que celle d'un seul bloc, donc aucun clic aux raccords.
    Un resampler par fragment, fermé par `process(..., last=True)`.
    """

    def __init__(self, rate_in: int, rate_out: int = DISCORD_RATE) -> None:
        g = math.gcd(rate_in, rate_out)
        self.up, self.down = rate_out // g, rate_in // g
        widest = max(self.up, self.down)
        if widest > 1:
            # Demi-longueur multiple de `down` : le retard du filtre est entier en sortie.
            self.half = self.down * math.ceil(32 * widest / self.down)
            self.taps = firwin(2 * self.half + 1, 0.95 / widest, window=("kaiser", 9.0)) * self.up
        self.history = np.zeros(0)
        self.base = 0  # indice absolu de history[0], toujours multiple de `down`
        self.n_in = 0
        self.n_out = 0

    def process(self, pcm: bytes, last: bool = False) -> bytes:
        samples = np.frombuffer(pcm, dtype="<i2")
        if max(self.up, self.down) > 1:
            samples = self._filter(samples, last)
        out = np.clip(np.rint(samples * MONO_TO_STEREO), -32768, 32767).astype("<i2")
        return np.repeat(out, 2).tobytes()

    def _filter(self, samples, last: bool):
        self.history = np.concatenate((self.history, samples))
        self.n_in += len(samples)
        # Sans `last`, on ne sort que les échantillons dont tout le support est arrivé.
        reach = 0 if last else self.half
        end = (self.n_in * self.up - reach + self.down - 1) // self.down
        if end <= self.n_out:
            return self.history[:0]

        filtered = upfirdn(self.taps, self.history, self.up, self.down)
        shift = self.half // self.down - self.base * self.up // self.down
        out = filtered[self.n_out + shift : end + shift]
        self.n_out = end

        oldest = max(0, (end * self.down - self.half) // self.up)
        base = oldest - oldest % self.down
        self.history = self.history[base - self.base :]
        self.base = base
        return out


class _Fragment:
    def __init__(self, payload: dict) -> None:
        self.key = (payload.get("correlation_id", ""), payload.get("sequence", 0))
        self.is_last = bool(payload.get("is_last"))
        self.start_event, self.end_event = speak_events(payload)
        self.pcm = bytearray()  # 48 kHz stéréo, pas encore lu
        self.resampler: StreamResampler | None = None  # None tant qu'aucun son n'est arrivé
        self.final = False
        self.started = False


class SpeechStream:
    """Le flux continu des fragments d'une réponse : `feed()` reçoit les payloads
    `io.voice.speak.chunk`, `read()` rend les trames de 20 ms au lecteur Discord.

    `emit(subject, event)` publie `io.voice.speak.start` quand le premier son d'un fragment
    part au lecteur, et `.end` quand le dernier est parti. `abort()` ferme tout ce qui
    reste : le lobe_frontal attend le `.end` du dernier fragment, il ne doit jamais manquer.

    Thread-safe : `feed`/`abort` sur la boucle asyncio, `read` sur le thread du lecteur.
    """

    def __init__(self, emit) -> None:
        self._emit = emit
        self._lock = threading.Lock()
        self._fragments: deque[_Fragment] = deque()
        self._tail: _Fragment | None = None
        self._dropped: tuple | None = None  # fragment abandonné en cours de synthèse
        self._closed = False
        self._dry = 0  # trames de suite sans rien à jouer

    @property
    def silent(self) -> bool:
        """Rien à jouer, et rien à attendre : inutile d'ouvrir le lecteur."""
        with self._lock:
            return all(f.final and not f.pcm for f in self._fragments)

    def feed(self, payload: dict) -> bool:
        """Ajoute une tranche. False : ce flux ne la prend pas, il en faut un nouveau."""
        with self._lock:
            key = (payload.get("correlation_id", ""), payload.get("sequence", 0))
            first = not payload.get("chunk")
            if self._closed:
                # Les tranches restantes d'un fragment abandonné sont absorbées, sinon
                # il rouvrirait une paire start/end.
                return key == self._dropped and not first
            tail = self._tail
            if tail is None or tail.final or tail.key != key or first:
                if tail is not None and tail.final and tail.is_last:
                    return False  # réponse complète : la suivante a son propre flux
                if tail is not None:
                    tail.final = True  # au cas où son marqueur de fin s'est perdu
                tail = self._tail = _Fragment(payload)
                self._fragments.append(tail)

            pcm = base64.b64decode(payload.get("pcm") or "")
            final = bool(payload.get("is_final"))
            if pcm and tail.resampler is None:
                tail.resampler = StreamResampler(payload["sample_rate"])
            if tail.resampler is not None:
                tail.pcm += tail.resampler.process(pcm, last=final)
            tail.final = final
            return True

    def read(self) -> bytes:
        """20 ms de PCM. Silence si la suite n'est pas encore là, b"" quand c'est fini."""
        with self._lock:
            if self._closed:
                return b""
            out = bytearray()
            while self._fragments and len(out) < FRAME_BYTES:
                fragment = self._fragments[0]
                need = FRAME_BYTES - len(out)
                # Tant que le fragment est ouvert, on ne joue que des trames pleines : un
                # trou au milieu d'une trame ferait un clic.
                if not fragment.final and len(fragment.pcm) < need:
                    break
                if fragment.pcm:
                    self._start(fragment)
                    out += fragment.pcm[:need]
                    del fragment.pcm[:need]
                if fragment.final and not fragment.pcm:
                    self._fragments.popleft()
                    self._finish(fragment)
                    if fragment.is_last:
                        self._closed = True
                        break

            if out:
                self._dry = 0
            elif not self._closed:
                self._dry += 1
                if self._dry > (STALL_FRAMES if self._fragments else IDLE_FRAMES):
                    self._abort()
            if self._closed and not out:
                return b""
            return bytes(out.ljust(FRAME_BYTES, b"\0"))

    def abort(self) -> None:
        """Ferme le flux (déconnexion, erreur, fin du lecteur). Sans effet s'il est vide."""
        with self._lock:
            self._abort()

    def _abort(self) -> None:
        if self._tail is not None and not self._tail.final:
            self._dropped = self._tail.key
        while self._fragments:
            fragment = self._fragments.popleft()
            # Un fragment fini sans aucun son, qui ne clôt rien, ne donne aucun événement.
            if fragment.resampler is not None or not fragment.final:
                self._start(fragment)
            self._finish(fragment)
        self._closed = True

    def _start(self, fragment: _Fragment) -> None:
        if not fragment.started:
            fragment.started = True
            self._emit("io.voice.speak.start", fragment.start_event)

    def _finish(self, fragment: _Fragment) -> None:
        if fragment.is_last:
            self._start(fragment)  # la fin d'une réponse part toujours, même sans son
        if fragment.started:
            self._emit("io.voice.speak.end", fragment.end_event)
