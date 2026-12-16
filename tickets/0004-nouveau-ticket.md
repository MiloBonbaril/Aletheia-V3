---
id: 4
title: Faire en sorte que les traces/messages possèdent une "destination"
status: termine
created: 2026-09-12
updated: 2026-12-16
service: tous
priority: normale
---

le but est de faire en sorte que lorsqu'on parle en vocal sur discord, qu'aucun message n'atterrissent en textuel.
(possibilité d'activer un paramètre "broadcast" envoyant à tous les receveurs)

## Fait (2026-12-16)

- Chaque interaction a un canal : `text`, `voice` ou `broadcast`. Le cortex le pose d'après le sujet
  d'entrée, le lobe_frontal le recopie sur chaque fragment de `lobe.fragment_stream`.
- `io_voix` ne dit pas une réponse `text`. Le cog texte d'`io_discord` n'écrit pas une réponse `voice`.
- Le paramètre broadcast : `BROADCAST_OUTPUT=true` dans le `.env` du lobe_frontal, ou
  `channel: broadcast` sur un message.
- Le LLM voit le canal (`[vocal]`, `[écrit]`) et la section `<channels>` du prompt lui dit comment
  répondre.
- Voir `docs/adr/0010-les-reponses-repartent-par-leur-canal.md` et `NATS_TOPICS.md` (Channels).

## Vérifié sur le bus (2026-12-16)

NATS, le vrai cortex, le vrai lobe_frontal (un faux llama-server sur le port 8080) et le vrai io_voix :

- `io.user.msg.text` → `cortex.prompt` `text` → fragments `text` ; le LLM reçoit `[écrit] Milo said: …`.
- `io.user.speak` → `cortex.prompt` `voice` → fragments `voice` ; le LLM reçoit `[vocal] Milo: …`.
- `channel: broadcast` → fragments `broadcast`.
- Deux messages texte de suite, voix active : les deux réponses en 0,25 s, sans l'attente de 60 s.
- io_voix produit l'audio des fragments `voice`, `broadcast` et sans canal ; rien pour `text` en 30 s.
- Le cog texte d'io_discord écrit les fragments `text`, `broadcast` et sans canal ; pas `voice`.

## Vérifié sur le vrai Discord (2026-12-16)

Profil discord, avec llama-server-aletheia-qwen-dpo à la place de Gemma 12B (la carte était partagée
avec un jeu) :

- Trois messages écrits dans le salon textuel : tours `text`, réponses écrites, aucun
  `io.voice.speak.audio` sur le bus.
- Quatre phrases dites en vocal : tours `voice`, fragments `voice`, audio produit et joué.
- Pendant l'essai, io_oreilles n'entendait rien : il ne trouvait pas `libonnxruntime.so` (il
  demandait au `python3` du système, et onnxruntime est dans le venv), et Silero VAD se bloquait à
  la première trame. Corrigé : il cherche d'abord dans le venv du dépôt.

## Confirmé (2026-12-16)

- Milo a regardé le salon textuel pendant l'essai vocal : il est resté vide.
