"""Le tour brouillon : commencer l'inférence avant la fin du tour de parole.

Le cortex publie `cortex.prompt.draft` pendant le silence qui peut finir le tour, puis le
`cortex.prompt` final environ 450 ms plus tard. Quand les deux ont le même texte (environ 7 fois
sur 10), la réponse est déjà en route : le tour l'« adopte » et reprend son flux.

Règle : un brouillon n'a aucun effet. Il n'écrit rien dans l'historique, ne change ni l'humeur ni
la mémoire et n'affiche rien dans la TUI. Il tient seulement le slot d'inférence
(INFERENCE_SEMAPHORE) et garde les chunks du flux en mémoire. À sa mort, le flux HTTP se ferme
avant que le slot se libère, donc llama-server rend son seul slot.

Le pas suivant : une réponse qui passe par un outil coûte une deuxième inférence, environ 270 ms de
plus (docs/audits/tool-turn-latency-2026-12-26.md). Quand le premier pas finit par des outils au
résultat prévisible sans effet (`foresee` : une lecture de la mémoire, l'accusé fixe de set_mood),
le brouillon ouvre aussi ce deuxième pas. Le tour exécute les outils pour de vrai, puis ne reprend
le deuxième flux que si ses messages sont strictement les mêmes (Draft.next_stream).

Le slot est libéré exactement une fois (Draft.release) : par le brouillon s'il meurt, par le tour
qui l'a adopté sinon (Draft.slot).

Vit hors de main.py pour être testable sans NATS, sans TUI et sans serveur.
"""

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Collection

from src import channels
from src.tool_step import foresee_results, read_tool_step

logger = logging.getLogger("LobeFrontal.DraftTurn")

# Attente du hippocampe.context.ready du brouillon.
CONTEXT_TIMEOUT_SECONDS = 0.5
# Un brouillon sans message final (tour jeté, transcription vide, la personne continue) meurt.
LIFETIME_SECONDS = 5.0


def build_turn_messages(prompt_builder, data: dict, context: dict) -> tuple[str, list[dict]]:
    """Le prompt étiqueté et les messages d'un tour. Le tour normal et le brouillon passent par
    ici : sans ça, adopter un brouillon ne donnerait pas la même requête."""
    # L'étiquette du canal ([vocal], [écrit]) suit l'horodatage : la section <channels> du
    # prompt système dit au LLM comment lire le message et comment répondre.
    prompt = channels.tag(channels.origin_of(data)) + data.get("prompt", "")
    messages = prompt_builder.build(prompt, data.get("images", []), data.get("audio"),
                                    context.get("history", []), context.get("context_summary") or None,
                                    context.get("rag_results", ""))
    return prompt, messages


def other_speaker_has_floor(floor: Collection[str], names: dict[str, str], prompt: str) -> bool:
    """Quelqu'un d'autre que l'auteur du brouillon a-t-il la parole ? L'auteur l'a encore : son
    tour n'est pas fini. Le cortex met son pseudo devant le texte. Le micro local ("") n'a qu'un
    locuteur."""
    return any(key and not prompt.startswith(f"{names.get(key, key)}: ") for key in floor)


def mismatch(draft: dict, final: dict) -> str | None:
    """Pourquoi ce `cortex.prompt` ne peut pas reprendre le brouillon, ou None s'il le peut."""
    if final.get("source") or final.get("images") or final.get("audio"):
        return "prompt proactif ou média"
    if final.get("_stale"):
        return "message périmé"
    if final.get("prompt") != draft.get("prompt"):
        return "texte différent"
    if (final.get("channel"), final.get("origin")) != (draft.get("channel"), draft.get("origin")):
        return "canal différent"
    return None


class Step:
    """Un flux du LLM gardé en mémoire : on le lit pendant qu'il se remplit, ou après."""

    def __init__(self):
        self.chunks: list = []
        self.error: Exception | None = None
        self.finished = False           # le flux est lu jusqu'au bout
        self.arrived = asyncio.Event()  # un chunk de plus, ou la fin du flux

    async def fill(self, open_stream, messages: list[dict]) -> None:
        stream = await open_stream(messages)
        try:
            async for chunk in stream:
                self.chunks.append(chunk)
                self.arrived.set()
        finally:
            await stream.close()  # aussi à l'annulation : llama-server libère son slot
        self.finished = True
        self.arrived.set()

    async def stream(self):
        """Les chunks déjà reçus, puis les suivants au fil de l'eau, un par un comme dans un flux
        en direct (le découpage en fragments en dépend).

        Comme un flux en direct aussi, il rend la main à la boucle avant chaque chunk : sinon
        les tâches de fond du tour (l'écriture du message utilisateur) passeraient après
        l'écriture de la réponse, et les fragments ne partiraient pas un par un."""
        index = 0
        await asyncio.sleep(0)  # aussi pour un flux vide
        while True:
            while index < len(self.chunks):
                await asyncio.sleep(0)
                yield self.chunks[index]
                index += 1
            if self.error is not None:
                raise self.error
            if self.finished:
                return
            self.arrived.clear()
            await self.arrived.wait()


class Draft:
    def __init__(self, data: dict, semaphore: asyncio.Semaphore, context: asyncio.Future):
        self.data = data
        self.semaphore = semaphore
        self.context = context       # futur du hippocampe.context.ready du brouillon
        self.started = time.monotonic()
        self.prompt: str = ""
        self.messages: list[dict] | None = None
        self.first = Step()
        self.ready = asyncio.Event()    # messages construits, ou brouillon mort
        self.next: Step | None = None   # le pas après les outils, ouvert d'avance
        self.next_messages: list[dict] | None = None
        self.decided = asyncio.Event()  # on sait s'il y a un pas d'avance
        self.task: asyncio.Task | None = None
        self.timer: asyncio.TimerHandle | None = None
        self.claimed: dict | None = None  # le message final qui le reprendra
        self.taken = False           # le worker l'a pris : il ne meurt plus
        self.holds_slot = False
        self.closed = False
        self.revive = True           # relancer la préchauffe à sa mort

    def release(self) -> None:
        if self.holds_slot:
            self.holds_slot = False
            self.semaphore.release()

    @property
    def error(self) -> Exception | None:
        return self.first.error

    def stream(self):
        """Le flux du premier pas."""
        return self.first.stream()

    async def foreseen(self) -> dict[str, str]:
        """Les résultats d'outils que le brouillon a déjà lus, par identifiant d'appel."""
        await self.decided.wait()
        return {m["tool_call_id"]: m["content"] for m in (self.next_messages or []) if m["role"] == "tool"}

    async def next_stream(self, messages: list[dict]):
        """Le flux du deuxième pas, si le brouillon l'a ouvert avec exactement ces messages. Sinon
        None, et le flux d'avance est fermé : le tour garde le slot et ouvre le sien."""
        await self.decided.wait()
        if self.next is not None and self.next.error is None and self.next_messages == messages:
            return self.next.stream()
        await self._stop()
        return None

    async def _stop(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.wait([self.task])

    async def aclose(self) -> None:
        """Ferme le flux, puis rend le slot."""
        await self._stop()
        self.release()

    @contextlib.asynccontextmanager
    async def slot(self):
        """Le slot d'un tour adopté : remplace `async with INFERENCE_SEMAPHORE`, sans trou."""
        try:
            yield
        finally:
            await self.aclose()


class DraftTurns:
    def __init__(self, semaphore: asyncio.Semaphore, warmer, pending_contexts: dict, build,
                 open_stream, enabled: bool = True, context_timeout: float = CONTEXT_TIMEOUT_SECONDS,
                 lifetime: float = LIFETIME_SECONDS, foresee=None):
        """`build` : (message, contexte) → (prompt, messages). `open_stream` : coroutine
        messages → flux du LLM. `pending_contexts` : correlation_id → futur du contexte.
        `foresee` : coroutine (outil, arguments) → son résultat, obtenu SANS effet de bord, ou
        None. Absente : le brouillon s'arrête au premier pas."""
        self.semaphore = semaphore
        self.warmer = warmer
        self.pending_contexts = pending_contexts
        self.build = build
        self.open_stream = open_stream
        self.enabled = enabled
        self.context_timeout = context_timeout
        self.lifetime = lifetime
        self.foresee = foresee
        self.current: Draft | None = None
        # correlation_id dont un context.ready tardif est normal (brouillons, finals adoptés).
        self.ignored: deque[str] = deque(maxlen=64)

    @property
    def alive(self) -> bool:
        return self.current is not None

    def offer(self, data: dict, busy: bool, queued: bool, floor: Collection[str], names: dict[str, str]) -> None:
        """Un `cortex.prompt.draft` arrive : on le lance si le moment le permet."""
        corr = data.setdefault("correlation_id", "")
        # Le cortex demande aussi le contexte d'un brouillon refusé : sa réponse est attendue.
        self.ignored.append(corr)
        if not self.enabled:
            return
        if busy or queued:
            refusal = "un tour est actif ou un message attend"
        elif other_speaker_has_floor(floor, names, data.get("prompt", "")):
            refusal = "une autre personne a la parole"
        elif self.semaphore.locked() and not (self.warmer.holds_slot or self.alive):
            refusal = "le slot d'inférence est pris"
        else:
            refusal = None
        if refusal:
            logger.debug(f"Brouillon ignoré : {refusal}.")
            return

        self.warmer.cancel()
        if self.current is not None:
            self._kill(self.current, "remplacé par un brouillon plus récent", revive=False)
        loop = asyncio.get_running_loop()
        context = self.pending_contexts[corr] = loop.create_future()
        draft = self.current = Draft(data, self.semaphore, context)
        draft.task = asyncio.create_task(self._run(draft))
        draft.task.add_done_callback(lambda _: self._task_done(draft))
        draft.timer = loop.call_later(self.lifetime, self._kill, draft, "aucun message final")

    def on_prompt(self, data: dict, alone: bool) -> None:
        """Un `cortex.prompt` arrive : un brouillon qui ne lui correspond pas meurt tout de suite.
        `alone` : faux si d'autres messages attendent déjà."""
        draft = self.current
        if draft is None:
            return
        if draft.claimed is not None:
            reason = "autre cortex.prompt"
        else:
            reason = mismatch(draft.data, data) or (None if alone else "autres messages en file")
        if reason:
            self._kill(draft, reason)
        else:
            draft.claimed = data
            draft.timer.cancel()  # le final est là : il peut encore attendre la parole libre

    async def adopt(self, final: dict, skipped: list[dict]) -> Draft | None:
        """Le worker prend `final` : rend le brouillon qui le sert, avec la propriété du slot
        (à rendre par `draft.slot()`), ou None pour un tour normal."""
        draft = self.current
        if draft is None:
            return None
        if skipped or draft.claimed is not final:
            self._kill(draft, "message sauté" if skipped else "autre message")
            return None
        self.current = None
        draft.taken = True
        try:
            await draft.ready.wait()
        except asyncio.CancelledError:
            await draft.aclose()
            raise
        if draft.error is not None or draft.messages is None:
            logger.info(f"🗑️ brouillon jeté : échec ({draft.error!r})")
            await draft.aclose()
            return None
        self.ignored.append(final["correlation_id"])  # son contexte ne sera pas lu
        logger.info(f"📝 brouillon adopté, {(time.monotonic() - draft.started) * 1000:.0f} ms après "
                    f"son départ (corr={final['correlation_id'][:8]}...)")
        return draft

    async def _run(self, draft: Draft) -> None:
        try:
            await self.semaphore.acquire()  # annulé pendant l'attente : rien n'est pris
            draft.holds_slot = True
            context = await asyncio.wait_for(draft.context, self.context_timeout)
            self._forget_context(draft)
            draft.prompt, draft.messages = self.build(draft.data, context)
            draft.ready.set()
            self.warmer.invalidate()  # le brouillon prend le slot
            await draft.first.fill(self.open_stream, draft.messages)
        except Exception as e:
            draft.first.error = e
        finally:
            draft.ready.set()
            draft.first.arrived.set()
        if draft.first.finished:
            await self._run_next(draft)

    async def _run_next(self, draft: Draft) -> None:
        """Ouvre le pas après les outils quand leurs résultats se connaissent d'avance. Un échec
        ici ne coûte que l'avance : le premier pas reste bon."""
        messages = list(draft.messages)  # le tour adopté ajoute les siens à draft.messages
        try:
            step = read_tool_step(draft.first.chunks) if self.foresee else None
            results = await foresee_results(step, self.foresee) if step else None
            if results is not None:
                draft.next_messages = [*messages, step, *results]
                draft.next = Step()
        except Exception as e:
            logger.info(f"Pas suivant non anticipé : {e!r}")
        finally:
            draft.decided.set()
        if draft.next is None:
            return
        try:
            await draft.next.fill(self.open_stream, draft.next_messages)
        except Exception as e:
            draft.next.error = e
            draft.next.arrived.set()

    def _forget_context(self, draft: Draft) -> None:
        corr = draft.data["correlation_id"]
        if self.pending_contexts.get(corr) is draft.context:
            self.pending_contexts.pop(corr)

    def _task_done(self, draft: Draft) -> None:
        """Appelé aussi pour une tâche annulée avant d'avoir commencé."""
        self._forget_context(draft)
        draft.ready.set()
        draft.decided.set()
        if draft.taken:
            return  # le slot appartient au tour
        if draft is self.current:
            if draft.error is None:
                return  # flux fini : il garde le slot jusqu'à l'adoption
            self.current = None
            draft.timer.cancel()
            logger.info(f"🗑️ brouillon jeté : échec ({draft.error!r})")
        self._close(draft)

    def _kill(self, draft: Draft, reason: str, revive: bool = True) -> None:
        if draft is not self.current:
            return
        self.current = None
        draft.timer.cancel()
        draft.revive = revive
        logger.info(f"🗑️ brouillon jeté : {reason}")
        if draft.task.done():
            self._close(draft)
        else:
            draft.task.cancel()  # _task_done rend le slot, une fois le flux fermé

    def _close(self, draft: Draft) -> None:
        if draft.closed:
            return
        draft.closed = True
        draft.release()
        if draft.revive:
            self.warmer.invalidate()
            self.warmer.schedule()
