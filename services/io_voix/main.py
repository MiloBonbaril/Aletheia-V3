import asyncio
import contextlib
import json
import os
import queue
from concurrent.futures import ThreadPoolExecutor

import nats
import numpy as np
import sounddevice as sd

from audio import AudioChunk, EMPTY, chunk_messages, encode_wav_b64, queue_fragment
from engine import build_engine, stream_fragment, warmup
from soundboard import LIPSYNC_RATE, Soundboard

# ================= Configuration =================
MUTE_LOCAL_PLAYBACK = os.getenv("MUTE_LOCAL_PLAYBACK", "false").lower() in ("1", "true")
# Le lobe_frontal retire l'outil play_sound après 15 s sans annonce (SOUNDBOARD_TTL_SECONDS).
SOUNDBOARD_ANNOUNCE_SECONDS = 5.0

# Un seul thread d'inférence. Ce n'est pas un réglage de performance : le moteur garde
# des caches KV persistants et des graphes CUDA capturés, tous deux liés à un seul flux
# de génération. Deux fragments synthétisés en parallèle corrompraient les deux.
inference_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Audio8Inference")
audio_sync_queue = queue.Queue()




# ================= Worker Audio Ultra-Basse Latence =================
def native_audio_player_worker(loop, nc, sample_rate):
    """
    Maintient le flux ALSA/PulseAudio/PipeWire ouvert en permanence.
    Zéro allocation dynamique au moment de jouer le son.
    """
    if MUTE_LOCAL_PLAYBACK:
        print("🔇 Lecture locale coupée (MUTE_LOCAL_PLAYBACK) — audio publié sur NATS uniquement.")
    else:
        print("🔊 Flux audio matériel persistant [OK]")

    # ponytail: nullcontext() plutôt qu'un `if` séparé pour ouvrir/sauter le stream —
    # `stream` vaut None des deux côtés du `with`, donc le reste de la boucle ne
    # branche que sur `if stream is not None`.
    stream_ctx = (
        contextlib.nullcontext()
        if MUTE_LOCAL_PLAYBACK
        else sd.OutputStream(samplerate=sample_rate, channels=1, dtype='float32')
    )
    with stream_ctx as stream:
        while True:
            item = audio_sync_queue.get()
            if item is None:
                break

            # `.start` et `.end` disent « le haut-parleur joue » et « il s'est tu » : c'est le
            # processus qui joue le son qui les publie. En mode muet, rien ne joue ici —
            # io_discord les publie autour de sa propre lecture. Sinon le lobe_frontal, io_yeux
            # et le benchmark croiraient Aletheia muette dès la fin de la synthèse.
            if nc and item.first and stream is not None:
                asyncio.run_coroutine_threadsafe(
                    nc.publish("io.voice.speak.start", json.dumps({
                        "sequence": item.sequence, "text": item.text, "is_last": item.is_last,
                        "correlation_id": item.correlation_id,
                    }).encode()), loop
                )

            # Écriture directe et synchrone dans le buffer de la carte son
            if stream is not None and item.samples.size:
                stream.write(item.samples.reshape(-1, 1))

            if nc and item.final and stream is not None:
                asyncio.run_coroutine_threadsafe(
                    nc.publish("io.voice.speak.end", json.dumps({
                        "sequence": item.sequence, "is_last": item.is_last,
                        "correlation_id": item.correlation_id,
                    }).encode()), loop
                )
            audio_sync_queue.task_done()

# ================= Programme Principal =================
async def main():
    loop = asyncio.get_running_loop()

    # Optimisation Linux : On s'assure que le process a une priorité décente
    try:
        os.nice(-5)
        print("⚡ Priorité processus ajustée (Nice -5)")
    except PermissionError:
        print("ℹ️ Lance en sudo ou configure un-security pour débloquer la priorité max.")

    # Parallélisation du chargement du moteur et de la connexion réseau NATS
    print("🧠 Chargement du moteur Audio8 & Connexion NATS...")

    async def load_engine():
        return await loop.run_in_executor(inference_executor, build_engine)

    engine_task = asyncio.create_task(load_engine())
    nats_task = asyncio.create_task(nats.connect("nats://localhost:4222", name="io_voix"))

    engine, nc = await asyncio.gather(engine_task, nats_task)
    print(f"🚀 Matériel synchronisé et connecté à NATS ({engine.sample_rate} Hz).")

    # Warmup : il compile les boucles chaudes et capture les graphes CUDA. Il dure une
    # trentaine de secondes au premier lancement, quelques secondes ensuite grâce au
    # cache Inductor. Sans lui, le premier fragment réel paierait toute la compilation.
    print("🔥 Compilation des graphes CUDA (~30 s au premier lancement)...")
    await loop.run_in_executor(inference_executor, warmup, engine)
    print("⚡ Moteur brûlant. Prêt à foudroyer le TTFS.")

    # Lancement du thread audio natif
    audio_thread = loop.run_in_executor(
        None, native_audio_player_worker, loop, nc, engine.sample_rate
    )

    # WAV de chaque fragment entier. Une file et une seule tâche : un dernier fragment vide
    # (encodage instantané) ne double pas le WAV du fragment précédent, et ni la synthèse ni
    # les tranches n'attendent l'encodage.
    wav_queue: asyncio.Queue[tuple] = asyncio.Queue()

    async def publish_wavs():
        while True:
            samples, rate, sequence, text, is_last, correlation_id = await wav_queue.get()
            try:
                audio_b64 = await loop.run_in_executor(
                    None, encode_wav_b64, samples, rate
                )
                await nc.publish("io.voice.speak.audio", json.dumps({
                    "sequence": sequence, "audio": audio_b64, "format": "wav", "is_last": is_last,
                    "text": text, "correlation_id": correlation_id,
                }).encode())
            except Exception as e:
                print(f"⚠️ Échec de publication audio : {e}")

    # Tranches PCM pour io_discord, qui joue dès la première. Une file et une seule tâche
    # de publication : l'ordre des tranches et des fragments est celui de la mise en file.
    chunk_queue: asyncio.Queue[dict] = asyncio.Queue()

    async def publish_chunks():
        while True:
            payload = await chunk_queue.get()
            try:
                await nc.publish("io.voice.speak.chunk", json.dumps(payload).encode())
            except Exception as e:
                print(f"⚠️ Échec de publication d'une tranche : {e}")

    # L'annonce part seulement ici, moteur chaud : avant, un son demandé attendrait la compilation.
    soundboard = Soundboard()

    async def announce_soundboard():
        while True:
            try:
                await nc.publish("io.voice.soundboard.state", json.dumps(soundboard.state()).encode())
            except Exception as e:
                print(f"⚠️ Échec d'annonce de la soundboard : {e}")
            await asyncio.sleep(SOUNDBOARD_ANNOUNCE_SECONDS)

    # Références gardées : asyncio peut détruire une tâche que rien ne référence.
    publishers = [
        asyncio.create_task(publish_chunks()), asyncio.create_task(publish_wavs()),
        asyncio.create_task(announce_soundboard()),
    ]

    def fragment_sink():
        """Le `put` d'un fragment : la carte son, et NATS quand io_voix est muet."""
        if not MUTE_LOCAL_PLAYBACK:
            return audio_sync_queue.put
        # call_soon_threadsafe est FIFO, depuis le thread d'inférence comme depuis la boucle.
        send = chunk_messages(
            engine.sample_rate,
            lambda payload: loop.call_soon_threadsafe(chunk_queue.put_nowait, payload),
        )

        def put(item):
            audio_sync_queue.put(item)
            send(item)

        return put

    async def play_sound(name: str, sequence: int, is_last: bool, correlation_id: str):
        """Un son de la soundboard prend la place d'un fragment : même file, même lecteur, donc il
        sort après la phrase qui le précède et avant la suivante. Le GPU n'y sert pas."""
        clip = await loop.run_in_executor(None, soundboard.clip, name, engine.sample_rate)
        if clip is None:
            print(f"⚠️ Son inconnu ou désactivé : {name}")
            return
        # Une seconde par tranche : un message NATS ne dépasse pas 1 Mo.
        step = engine.sample_rate
        pieces = (clip[i:i + step] for i in range(0, clip.size, step))
        queue_fragment(pieces, sequence, "", is_last, fragment_sink(), correlation_id)
        mouth = await loop.run_in_executor(None, soundboard.clip, name, LIPSYNC_RATE)
        wav_queue.put_nowait((mouth, LIPSYNC_RATE, sequence, "", is_last, correlation_id))

    async def fragment_handler(msg):
        try:
            data = json.loads(msg.data.decode())
            text = data.get("text", "")
            sequence = data.get("sequence", 0)
            is_last = data.get("is_last", False)
            correlation_id = data.get("correlation_id", "")
            on_text_channel = data.get("channel") == "text"
            if data.get("sound"):
                # Un son demandé par écrit sort quand même dans le vocal. La voix ne dira rien
                # d'autre de cette réponse : ce son la termine, pour le lecteur.
                await play_sound(data["sound"], sequence, on_text_channel, correlation_id)
                return
            # Une réponse au canal texte ne passe pas par la voix (NATS_TOPICS.md,
            # lobe.fragment_stream). Sans canal (lobe_frontal pas à jour) : la voix la dit.
            if on_text_channel:
                return

            def publish_audio(samples):
                wav_queue.put_nowait((samples, engine.sample_rate, sequence, text, is_last, correlation_id))

            if not text.strip():
                if is_last:
                    fragment_sink()(AudioChunk(EMPTY, sequence, "", True, True, True, correlation_id))
                    publish_audio(EMPTY)
                return

            def inference_job():
                """Pousse chaque tranche dès qu'elle est prête, sans attendre la fin.

                Tourne dans le thread d'inférence ; le `put` du fragment est thread-safe.
                """
                try:
                    pieces = queue_fragment(
                        stream_fragment(engine, text), sequence, text, is_last,
                        fragment_sink(), correlation_id,
                    )
                except Exception as e:
                    print(f"⚠️ Échec d'inférence : {e}")
                    return None
                return np.concatenate(pieces) if pieces else None

            samples = await loop.run_in_executor(inference_executor, inference_job)

            # Le fragment entier part aussi en un seul WAV : le contrat
            # `io.voice.speak.audio` reste « un message par fragment » pour io_visage.
            # Une synthèse ratée sur le dernier fragment publie quand même la fin de la réponse,
            # vide.
            if samples is not None or is_last:
                publish_audio(samples if samples is not None else EMPTY)

        except Exception as e:
            print(f"⚠️ Erreur Stream Handler: {e}")

    await nc.subscribe("lobe.fragment_stream", cb=fragment_handler)
    print("👂 Écoute réseau active sur 'lobe.fragment_stream'. Donnez-moi du texte.")

    try:
        while True:
            await asyncio.sleep(3600)
    except KeyboardInterrupt:
        print("\nArrêt propre du pipeline...")
    finally:
        audio_sync_queue.put(None)
        await nc.close()

if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
