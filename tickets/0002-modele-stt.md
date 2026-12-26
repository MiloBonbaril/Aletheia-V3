---
id: 2
title: Veille du modèle STT
status: amelioration-continue
service: io_oreilles
priority: normale
created: 2026-09-12
updated: 2026-12-26
---

Axe de veille permanente : ce ticket ne se ferme jamais. Un nouveau modèle de transcription sort, on
l'essaie, on note le résultat ici.

## État actuel

- Modèle : Parakeet TDT 0.6B v3, GGUF en `Q8_0`, servi par transcribe.cpp dans `io_oreilles`. En
  service depuis le 2026-12-16.
- Segmentation par Silero VAD avant la transcription. Un tour se ferme après environ 670 ms de
  silence ; un brouillon part dès 192 ms, pour que le LLM commence avant la fin du tour.
- Les mots à reconnaître (noms propres, termes du projet) sont dans `config/VOCABULARY.txt`.
- La compilation GPU (`cargo build --release --features cuda`) est nécessaire : sans elle, la
  transcription ne tient pas le temps réel.
- Deux sources : le microphone local, ou l'audio PCM par locuteur venu de `io_discord` avec
  `--discord`.

## Cible

- La transcription entre dans le budget de 300 ms jusqu'au premier son : tout ce qu'elle prend est
  pris au reste de la chaîne.
- Le français doit passer sans forcer la langue à la main.
- L'identité du locuteur doit survivre au passage, jusqu'au prompt du `lobe_frontal`.
- La mémoire GPU compte : la carte est partagée avec le LLM et le TTS.

## Méthode

Mesurer avec `services/benchmark` sur un pipeline vivant. Un essai sans mesure ne vaut rien.

## Journal des essais

| Date | Modèle essayé | Mesure | Verdict |
|---|---|---|---|
| 2026-09-12 | Whisper large-v3-turbo (CTranslate2) | référence en service ; 102 ms de médiane, 1602 Mio de VRAM | retenu, remplacé depuis |
| 2026-12-16 | Nemotron 3.5 ASR Q8_0 | erreurs de mots 29,7 % (Discord), 9,3 % (FLEURS) ; 16 extraits vides sur 280 ; 201 ms de médiane, 1170 Mio | écarté |
| 2026-12-16 | Parakeet TDT 0.6B v3 Q8_0 | erreurs de mots 9,8 % (Discord), 5,0 % (FLEURS) ; aucun extrait vide sur 280 ; 78 ms de médiane, 1160 Mio | retenu |
