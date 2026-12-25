# Audit: the latency of the main pipeline after the changes — 2026-12-25

Date: 2026-12-25. Mode: measurement of the working tree. The subject is the time to the first sound
of the main pipeline. This report follows `docs/audits/pipeline-latency-2026-11-04.md`.

## 1. Result

- The median time to the first sound goes from 1334 ms to 384 ms for a text message.
- The median time goes from 2099 ms to 852 ms for a voice turn, from the physical end of the speech.
- From the end-of-turn decision, the median is approximately 95 ms for a voice turn with an adopted
  draft.
- A target of 100 ms from the physical end of the speech or from a text message is out of reach with
  the current conditions (section 5).

## 2. Method

- **Hardware:** RTX 5070 Ti, 16 GB.
- **Models, no change:** Qwen3.5-4B DPO Q4_K_M, EmbeddingGemma 2, Parakeet, Audio8.
- **Bench:** the full real chain: `cortex`, `hippocampe` on a disposable database, `lobe_frontal`,
  `io_voix` and `io_oreilles --discord`. The bench does the work of `io_discord`.
- **Voice input:** synthetic sentences.
- **End point:** the first sound that `io_discord` can play.
- **Before:** `io_discord` waits for the full WAV file of the fragment.

## 3. Measurements

### 3.1 End to end

Each time is a median. The brackets give the minimum and the maximum.

| Path | Before | After |
|---|---|---|
| Text message | 1334 ms [940..2139], n=10 | 384 ms [316..646], n=15 |
| Voice turn, from the physical end of the speech | 2099 ms [1860..2722], n=6 | 852 ms [806..1284], n=25 |
| Voice turn, no draft (`LLM_DRAFT_TURNS=false`, first chunk of 2 frames) | — | 1230 ms [1037..1611], n=10 |

### 3.2 Voice turn from `io.user.speak`

- The sample has 26 turns. Each turn adopts its draft.
- The median time from `io.user.speak` to the first sound is 61 ms.
- 19 turns of 26 take 68 ms or less. The other turns take 102 to 491 ms.
- The slowest turns (291 to 491 ms) come mostly from the question about a memory. The probable cause
  is a memory tool call, thus a second inference. This cause is not proven.
- The final transcription takes 34 ms (median) and 40 ms (maximum).
- Thus the time from the end-of-turn decision to the first sound is approximately 95 ms. This value
  is the sum of the two medians. It is not a measured median.

### 3.3 Stages

| Stage | Before | After |
|---|---|---|
| Memory search | 17.7 ms | 4.7 ms |
| Context | approximately 26 ms | approximately 9 ms |
| First sound of the TTS, first chunk of 2 frames | 94 ms | 27 ms |
| First sound of the TTS, first chunk of 3 frames (default) | — | 36 ms |
| Discord playback, first frame | 48.5 ms (`ffmpeg`) | 2.2 ms |

The Discord playback value is not verified with a real Discord voice channel.

### 3.4 Buffer margin of the voice

The margin is the smallest time before the player has no more audio.

| Configuration | Minimum margin |
|---|---|
| Current, text message | 73 ms |
| Current, voice turn | 79 ms |
| Chunk sizes 2, 3, 5 and an immediate cache warm-up | 5 ms |
| Chunk sizes 3, 4, 5 and an immediate cache warm-up | -2 ms |

## 4. Quality

- The final transcription does not change. The draft is a copy.
- The TTS uses the same weights and the same random draws. The cached prefill gives a different bf16
  rounding, thus different codes.
- The table compares the two prefill paths with a float32 reference on 25 texts. The value is the
  total variation distance.

| Prefill path | Median | Maximum |
|---|---|---|
| Cached | 1.9 % | 6.3 % |
| Full | 1.8 % | 3.5 % |

- Parakeet transcribes 48 clips of each variant again. Each variant gives 3 wrong words of 492.
- No person listens to the audio.

## 5. Proof for the target of 100 ms

### 5.1 Voice turn, from the physical end of the speech

The service waits for 21 silent frames of 32 ms, thus 672 ms. This wait alone is longer than 100 ms.

A shorter wait cuts sentences. The data is 144 real utterances of a private local corpus. Silero
(threshold 0.5) finds these internal pauses:

| Internal pause | Utterances with such a pause |
|---|---|
| 96 ms or more | 61 % |
| 192 ms or more | 51 % |
| 320 ms or more | 44 % |
| 672 ms or more | 31 % |

Thus an end of turn after 96 ms of silence cuts 61 % of the utterances.

The clips come from a dataset. One clip can contain several sentences, thus the percentage depends on
the corpus. This Silero is the v6 model of a different package. It is not exactly the model of the
service.

### 5.2 Text message

**Tokens before the end of the first sentence, on 8 questions:**

| Part | Median |
|---|---|
| Reasoning | 39.5 tokens |
| First sentence | 13.5 tokens |
| Sum | 53.5 tokens (minimum 47, maximum 69) |

**Smallest time for one pass of the LLM.** The model sizes come from the GGUF file.

- The model is 2.772 GB. The MTP block is 0.0746 GB. The embedding is 0.5215 GB, and the output
  shares it.
- The bandwidth of the card is 896 GB/s.
- One pass of the model reads 2.698 GB or more, thus it takes 3.01 ms or more.
- One MTP step reads 0.596 GB or more, thus it takes 0.67 ms or more.
- One cycle with 4 MTP drafts takes 5.67 ms. It gives 5 tokens at most.
- The measurement is 3.11 tokens for each cycle (8317 drafts accepted of 15748).

**Floor for 53.5 tokens:**

| Part | Measured acceptance | Perfect acceptance |
|---|---|---|
| LLM | 17.2 cycles, 98 ms | 61 ms |
| NATS and context | 9 to 10 ms | 9 to 10 ms |
| Prefill, one pass at least | 3 ms | 3 ms |
| TTS | 36 ms | 36 ms |
| **Total** | **approximately 146 ms** | **approximately 109 ms** |

The floor uses 100 % of the bandwidth. No real engine gets this value. The real measurements are a
prefill of 55 to 67 ms and a generation of approximately 300 to 370 tokens/s.

**Conclusion:** a different inference engine is not sufficient. The floor applies to these
conditions:

- this model;
- this card;
- this MTP with 4 drafts;
- the learned reasoning;
- a full first sentence before the synthesis.

The floor says nothing about other conditions.

### 5.3 Voice turn, from the end-of-turn decision

Most turns with an adopted draft get to 100 ms. The LLM works during the silence.

## 6. Limits

- On the bench, each turn of section 3.2 adopts its draft. Offline, on 144 real clips, the draft text
  is equal to the final text in 70 % of the cases.
- A real Discord voice channel is not tested.
- A `<recall>` section in the prompt adds approximately 200 ms of prefill.

## 7. Options for the operator

These options are not done.

| Option | Effect | Cost |
|---|---|---|
| Decrease the end-of-turn silence | The answer starts earlier. | The service cuts persons who make a pause. |
| Move `<recall>` to the user message | The prefill of a turn with a recall is shorter. | The learned format changes. This needs a new training or an evaluation. |
| Set `STT_DRAFT_SILENCE_MS=448` | 81 % of the drafts have the correct text. | The draft starts later, thus it gains less time. |
