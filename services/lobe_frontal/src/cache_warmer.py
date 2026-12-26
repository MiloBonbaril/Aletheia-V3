"""Préchauffe le cache de llama-server pendant que le lobe_frontal ne génère rien.

La fenêtre d'historique glisse à chaque tour et <recall> change : llama-server retraite alors
des milliers de tokens avant le premier mot. Le modèle est hybride, donc le serveur ne sait que
revenir à un checkpoint ; il en pose un à la fin de chaque prompt traité et un au dernier message
utilisateur. Deux requêtes, envoyées hors des tours, les placent là où le prochain tour en a besoin :

- étage A : le prompt brut coupé juste avant la place de <recall> (/apply-template puis
  /completion avec n_predict=0) ;
- étage B : le prompt entier sans rappel, avec l'historique du prochain tour et un message
  utilisateur vide (max_tokens=1).

Règle : une préchauffe ne retarde jamais un tour. Elle ne part que si aucun tour n'est actif,
l'arrivée d'un message l'annule (ce qui ferme la connexion HTTP, donc libère le slot), et tout
échec reste un log. Vit hors de main.py pour être testable sans NATS ni serveur.
"""

import asyncio
import copy
import json
import logging
import time

logger = logging.getLogger("LobeFrontal.CacheWarmer")

# Préfixe des correlation_id des hippocampe.context.build de la préchauffe.
CORRELATION_PREFIX = "warmup-"
# Tient la place du rappel dans le prompt rendu : on coupe juste avant lui.
RECALL_SENTINEL = "@@RECALL@@"
_RECALL_OPENING = "\n\n  <recall>"


def cut_before_recall(prompt: str) -> str | None:
    """Le début du prompt rendu, jusqu'à la section <recall> qui porte la sentinelle (exclue).
    None si le prompt rendu ne contient pas cette section."""
    sentinel = prompt.find(RECALL_SENTINEL)
    if sentinel < 0:
        return None
    # rfind depuis la sentinelle : un « <recall> » écrit dans un fichier de config ne compte pas.
    cut = prompt.rfind(_RECALL_OPENING, 0, sentinel)
    return prompt[:cut] if cut >= 0 else None


class CacheWarmer:
    def __init__(self, interface, prompt_builder, semaphore: asyncio.Semaphore, fetch_context,
                 settings, is_idle, enabled: bool = True):
        """`fetch_context` : coroutine qui rend le hippocampe.context.ready du prochain tour.
        `settings` : rend (model, temperature, top_p, reasoning_effort), lus à chaque préchauffe
        (la TUI change l'effort). `is_idle` : faux dès qu'un tour génère ou attend."""
        self.interface = interface
        self.prompt_builder = prompt_builder
        self.semaphore = semaphore
        self.fetch_context = fetch_context
        self.settings = settings
        self.is_idle = is_idle
        self.enabled = enabled
        self._task: asyncio.Task | None = None
        self._seen = None            # _signature() de la dernière préchauffe lancée
        self._warm_key: str | None = None  # entrée exacte que le serveur a déjà en cache
        self.holds_slot = False      # la préchauffe tient le slot (src/draft_turn.py)
        self._not_before = 0.0       # time.monotonic() avant lequel aucune requête ne part

    def _signature(self) -> tuple:
        """Ce qui change le début du prompt rendu. Les outils en font partie : la soundboard va et
        vient avec io_voix."""
        return self.prompt_builder.build_system_prompt(), self.prompt_builder.tools_schema, self.settings()[3]

    def cancel(self) -> None:
        """Annule la préchauffe en cours. Sans effet s'il n'y en a pas."""
        if self._task is not None:
            self._task.cancel()

    def invalidate(self) -> None:
        """Une autre requête a occupé le slot : ce qui était chaud ne l'est peut-être plus."""
        self._warm_key = None

    def schedule(self, delay: float = 0.0) -> None:
        """Lance une préchauffe en tâche de fond si le moment le permet. Aucune requête ne part
        avant `delay` secondes. L'échéance reste valable pour les préchauffes suivantes : un
        `schedule()` sans délai (mood, réflexion) remplace la tâche en attente sans l'avancer."""
        if not self.enabled or not self.is_idle():
            return
        previous = self._task
        self.cancel()
        self._seen = self._signature()
        self._not_before = max(self._not_before, time.monotonic() + delay)
        self._task = asyncio.create_task(self._run(previous))

    def prompt_changed(self) -> None:
        """Le prompt système a pu changer (mood, fichiers de config) : ne relance que si son
        texte RENDU diffère de celui de la dernière préchauffe."""
        if self.enabled and self._signature() != self._seen:
            self.schedule()

    async def _run(self, previous: asyncio.Task | None) -> None:
        try:
            if previous is not None:
                await asyncio.wait([previous])  # qu'elle ait rendu le sémaphore
            await asyncio.sleep(max(0.0, self._not_before - time.monotonic()))
            await self._warm()
        except Exception as e:
            logger.info(f"Préchauffe abandonnée : {e!r}")

    async def _warm(self) -> None:
        context = await self.fetch_context()
        history = context.get("history", [])
        summary = context.get("context_summary") or None
        model, temperature, top_p, effort = self.settings()

        def body(rag_results: str) -> dict:
            # build() modifie les messages de l'historique (compaction) : une copie par rendu.
            messages = self.prompt_builder.build("", [], None, copy.deepcopy(history), summary, rag_results)
            return self.interface.chat_body(messages, model, self.prompt_builder.tools_schema,
                                            temperature, top_p, effort)

        key = json.dumps([model, effort, self.prompt_builder.build_system_prompt(summary),
                          self.prompt_builder.tools_schema, history], default=str)
        if key == self._warm_key:
            return
        if not self.is_idle() or self.semaphore.locked():
            return

        async with self.semaphore:
            self.holds_slot = True
            try:
                start = time.monotonic()
                try:
                    prompt = cut_before_recall(await self.interface.apply_template(body(RECALL_SENTINEL)))
                    if prompt is not None:
                        await self.interface.prefill(prompt)
                except Exception as e:
                    # Un vieux serveur sans /apply-template : l'étage B reste utile.
                    logger.debug(f"Préchauffe, étage A impossible : {e!r}")
                middle = time.monotonic()
                await self.interface.warm_chat(body(""))
                self._warm_key = key
                logger.info(f"🔥 Cache préchauffé : étage A {(middle - start) * 1000:.0f} ms, "
                            f"étage B {(time.monotonic() - middle) * 1000:.0f} ms")
            finally:
                self.holds_slot = False
