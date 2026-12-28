"""Choix du message auquel le LLM répond quand plusieurs attendent (file « le dernier gagne »).

Vit hors de main.py pour être testable sans NATS, sans TUI et sans interface d'inférence.
Voir docs/audits/io_oreilles-discord-multi-speaker-2026-10-12.md, P1.
"""


# La voix compte comme active si un io.voice.speak.* est arrivé dans les 10 dernières minutes.
# Même règle que io_yeux (io_yeux/core.py, VOICE_ACTIVE_WINDOW) : les deux services doivent
# s'accorder sur « Aletheia a une voix ».
VOICE_ACTIVE_WINDOW = 600.0


def voice_active(last_seen: float | None, now: float) -> bool:
    """Un lecteur joue-t-il la voix d'Aletheia ? Si oui, le tour attend la fin de sa parole,
    même quand le premier `io.voice.speak.start` tarde (synthèse d'un fragment entier en
    profil discord, file de lecture d'io_discord)."""
    return last_seen is not None and now - last_seen <= VOICE_ACTIVE_WINDOW


def apply_voice_activity(floor: dict[str, int], event: dict) -> None:
    """Met à jour le nombre de tours ouverts par locuteur avec un `io.user.voice.activity`.
    La parole est libre quand `floor` est vide. On compte, parce que la fin d'un tour attend sa
    transcription : elle peut arriver après le début du tour suivant du même locuteur. Une fin
    sans début est ignorée. La clé est `speaker_id` : un pseudo change,
    l'identifiant Discord non. Le micro local n'a pas d'identifiant : il compte comme ""."""
    speaker = event.get("speaker_id") or ""
    if event.get("speaking"):
        floor[speaker] = floor.get(speaker, 0) + 1
    elif floor.get(speaker, 0) > 1:
        floor[speaker] -= 1
    else:
        floor.pop(speaker, None)


# Le message de la dernière personne à parler passe par le cortex (~1 ms) : il suit normalement
# la fin de parole, mais la boucle peut traiter les deux dans l'autre ordre.
FREED_MARGIN_SECONDS = 0.05


def last_word_arrived(inbox: list[dict], freed_at: float, speaker: str | None) -> bool:
    """Le message de la personne qui vient de libérer la parole est-il dans la file ? Si oui,
    la marge après la parole libre n'a plus de raison d'être.

    `speaker` est le pseudo de son `io.user.voice.activity`, que le cortex met devant la
    transcription ; None pour le micro local. Seul un message vocal compte : un message écrit
    arrivé pendant la marge ne dit rien de la transcription attendue. `_arrived` est la date
    d'arrivée que prompt_handler pose."""
    prefixes = (f"{speaker}: ", f"{speaker} said (voice):")
    return any(
        m.get("_arrived", 0.0) >= freed_at - FREED_MARGIN_SECONDS
        and not m.get("source")
        and (m.get("origin") or m.get("channel")) == "voice"
        and (speaker is None or m.get("prompt", "").startswith(prefixes))
        for m in inbox
    )


def take_latest(batch: list[dict]) -> tuple[list[dict], dict | None]:
    """Sépare la file en (messages à écrire en mémoire sans réponse, message à répondre).

    Le dernier message utilisateur gagne. Un prompt proactif cède toujours sa place à un
    message utilisateur et n'entre jamais dans l'historique comme message sauté. Un prompt
    proactif qui a attendu (`_stale`) est jeté : un tour a eu lieu pendant l'attente, donc
    l'ennui qui l'a produit ne tient plus.
    """
    users = [m for m in batch if not m.get("source")]
    if users:
        return users[:-1], users[-1]
    fresh = [m for m in batch if not m.get("_stale")]
    return [], (fresh[-1] if fresh else None)


def is_for_turn(event: dict, correlation_id: str) -> bool:
    """Un événement `io.voice.speak.*` appartient-il au tour en cours ?

    Un événement sans `correlation_id` (un publieur pas encore à jour) compte pour le tour
    en cours : mieux vaut libérer la file un peu tôt que l'attendre jusqu'au plafond.
    """
    return event.get("correlation_id", "") in ("", correlation_id)
