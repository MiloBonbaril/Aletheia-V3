---
id: 1
title: Veille du modèle LLM
status: amelioration-continue
service: lobe_frontal
priority: haute
created: 2026-09-12
updated: 2026-12-26
---

Axe de veille permanente : ce ticket ne se ferme jamais. Un nouveau modèle sort, on l'essaie, on
note le résultat ici.

## État actuel

- Modèle : Qwen3.5 4B affiné pour Aletheia (LoRA, puis DPO tour 2, puis 200 pas de RL, « rl2 »),
  quantification `Q4_K_M`, servi par `llama-server` (entrée `llama-server-aletheia-qwen-dpo` de
  `services/terminal`).
- Décodage spéculatif : tête MTP du modèle, réentraînée, 4 jetons au plus par passe.
- Contexte de 32 768 jetons, toutes les couches sur le GPU, attention flash active.
- Une seule requête à la fois (`--parallel 1`).
- Température 0,1 et `top_p` 0,95, dans le `.env` de `lobe_frontal`.
- Gemma-4 12B reste dans `services.toml` (entrée `llama-server`) : les profils du terminal la
  lancent encore.

## Cible

- Temps jusqu'au premier jeton **sous 200 ms**, mesuré par `services/benchmark`.
- Les cinq outils — `save_to_memory`, `get_from_memory`, `stay_silent`, `set_mood`, `play_sound` —
  appelés de façon fiable à la température de production, pas seulement une fois sur cinq.
- Réponse en français, sans fuite de balise XML du prompt système.
- Le modèle partage 16 Go de VRAM avec `io_voix` et `io_oreilles` : un modèle qui tient la latence
  mais prend toute la carte ne passe pas.

## Méthode

Le banc isolé `services/lobe_frontal/eval/` compare plusieurs modèles en parlant HTTP directement à
`llama-server`, hors NATS. Lancer `python eval/dump_history.py` d'abord, sinon seul le scénario
`froid` est mesuré. Lancer sur un GPU au repos.

Ne jamais mesurer une latence à la main.

## Journal des essais

| Date | Modèle essayé | Mesure | Verdict |
|---|---|---|---|
| 2026-09-12 | Gemma-4 12B QAT + brouillon MTP | référence en service | retenu, remplacé depuis |
| 2026-12-04 | Qwen3.5 4B Aletheia DPO tour 2 + tête MTP d'origine | 196 → 278 jetons/s (n-max 2), +0,4 Go de VRAM | retenu |
| 2026-12-04 | Même modèle, tête MTP réentraînée | 304 jetons/s (n-max 4), contre 254 avec la tête d'origine et 182 sans MTP, sur 60 tours | retenu |
| 2026-12-08 | Qwen3.5 4B Aletheia rl2 (DPO tour 2 + 200 pas GRPO) | bonne action 85 % contre 77 % pour le DPO ; `get_from_memory` 80 % contre 74 % ; `stay_silent` 83 % contre 93 % | retenu |
