"""Les canaux d'une interaction : par où le message arrive, et par où la réponse repart.

Le cortex met `channel` sur chaque `cortex.prompt` : `text` pour `io.user.msg.text`, `voice` pour
`io.user.speak` et `io.user.speak.raw`, `voice` pour un prompt proactif. Le lobe_frontal recopie
la destination sur chaque fragment de `lobe.fragment_stream` : `io_voix` ne lit pas un fragment
`text`, et `io_discord` n'écrit pas un fragment `voice`. `broadcast` va à tous les modules.
Voir NATS_TOPICS.md, `cortex.prompt` et `lobe.fragment_stream`.

Vit hors de main.py pour être testable sans NATS, sans TUI et sans interface d'inférence.
"""

TEXT = "text"
VOICE = "voice"
BROADCAST = "broadcast"
CHANNELS = (TEXT, VOICE, BROADCAST)

# L'étiquette qui suit l'horodatage du message utilisateur. La section <channels> du prompt
# système l'explique au LLM. Elle entre aussi dans l'historique : le LLM voit le canal de
# chaque ancien message.
TAGS = {TEXT: "[écrit]", VOICE: "[vocal]"}


def channel_of(message: dict) -> str | None:
    """Le canal d'un `cortex.prompt`, ou None pour un cortex pas encore à jour."""
    channel = message.get("channel")
    return channel if channel in CHANNELS else None


def origin_of(message: dict) -> str | None:
    """Le canal d'entrée d'un `cortex.prompt` (`text` ou `voice`), pour l'étiquette du prompt.
    `origin` reste `text` ou `voice` quand `channel` vaut `broadcast`. Sans `origin` (un cortex
    plus ancien), le canal sert d'entrée."""
    origin = message.get("origin")
    return origin if origin in TAGS else channel_of(message)


def destination(channel: str | None, broadcast: bool) -> str:
    """Où la réponse va. `BROADCAST_OUTPUT` envoie tout à tous les modules. Un message sans
    canal connu va à tous, comme avant l'existence des canaux."""
    if broadcast or channel not in CHANNELS:
        return BROADCAST
    return channel


def is_spoken(destination: str) -> bool:
    """La réponse passe-t-elle par la voix ? Sinon, aucun `io.voice.speak.end` ne viendra."""
    return destination != TEXT


def tag(channel: str | None) -> str:
    """L'étiquette du canal, suivie d'une espace, ou "" sans canal d'entrée (broadcast, inconnu)."""
    label = TAGS.get(channel)
    return f"{label} " if label else ""
