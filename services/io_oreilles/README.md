# 👂 I/O Oreilles (STT)

This service gives hearing to Nexus-V. It changes an audio stream into text in real time. It is
written in **Rust**.

## 🎯 Functions

- **Audio capture:** it listens continuously to the physical microphone.
- **Voice activity detection (VAD):** it uses **Silero VAD** to find the speech segments and to
  ignore the background noise. It refuses a segment that holds less than 256 ms of speech (see
  below).
- **Transcription (STT):** it changes the speech into text with **transcribe.cpp** (ggml) and the
  **Parakeet TDT 0.6B v3** model, quantized in **Q8_0** (GGUF). Parakeet replaced Nemotron 3.5 ASR
  on 2026-12-16: on real Discord speech, it gives a third of the errors (see "Real speech").
- **Vocabulary:** it boosts the words of `config/VOCABULARY.txt` (names such as `Aletheia` or
  `DaerDestructor`). It reads the file again when the file changes (see below).
- **Long turns:** it cuts the audio at 25 s and transcribes each part immediately, but it publishes
  one text only, at the end of the turn (see below).
- **Attack of the first word:** the segment starts 224 ms before the decision of the VAD, so the
  start of the first word is not lost.
- **Event output:** it publishes the text on `io.user.speak` at the end of each turn of speech.
  It also publishes `io.user.voice.activity`: `speaking: true` when a turn holds 8 frames of
  speech, and `speaking: false` after the `io.user.speak` of that turn. The `lobe_frontal` uses it
  to wait for the free floor.
- **Draft transcription:** early in a pause, it publishes the text of the turn so far on
  `io.user.speak.draft`. The pipeline can then prepare the answer before the turn ends (see below).
- **Discord mode:** with the `--discord` flag, it processes the audio of a Discord voice channel. It
  runs an independent VAD pipeline for each speaker. Thus a person who stops to speak does not cut
  the sentence of a different person. The events carry the name of the speaker. When no frame
  comes from a speaker for 1 s, the speaker has left (the member left the channel, or the bot left
  it): the service closes the open turn of that speaker, publishes it, and removes the pipeline.

## ⚙️ Configuration and start

### Prerequisites

- `libonnxruntime.so`, for Silero VAD.
- The Parakeet TDT 0.6B v3 model in the GGUF format (740 MB).
- CMake and, for the GPU build, the CUDA toolkit: the `transcribe-cpp` crate compiles transcribe.cpp
  and ggml from the source.

### STT model

The `model/` directory is not in git. Get the model one time:

```bash
hf download handy-computer/parakeet-tdt-0.6b-v3-gguf \
  parakeet-tdt-0.6b-v3-Q8_0.gguf \
  --local-dir model/parakeet-tdt-0.6b-v3
```

The service transcribes each segment of the VAD on the **offline** path of transcribe.cpp.
Parakeet TDT v3 has no streaming path, and the vocabulary operates on the offline path only.

`STT_LANGUAGE` gives the language (`fr-FR` by default). The service adapts it to the table of the
model: Parakeet TDT v3 takes a short code (`fr`) and refuses `fr-FR`, Nemotron 3.5 takes a locale
(`fr-FR`). A language that the model does not have gives the detection of the model, with a
warning. On the measured French corpora, `fr` and `auto` give the same text.

The previous model, Nemotron 3.5 ASR, still operates with the same code: set `STT_MODEL_PATH` to
its GGUF (`handy-computer/nemotron-3.5-asr-streaming-0.6b-gguf`).

### Vocabulary

`config/VOCABULARY.txt` holds the words that the model must recognize: one term on each line. A
term can hold more than one word. `#` starts a comment.

```
Aletheia
Milo
DaerDestructor
```

The service reads the file again before a segment when the date of the file changes. Thus an edit
operates at the next segment, with no restart. The `Config` tab of `services/terminal` edits this
file. A missing file gives an empty list: the service continues.

The vocabulary is a bias on the greedy RNN-T decoder (shallow fusion, as the phrase boosting of
NeMo). Each token that continues a term that the model started gets a bonus of 3.0 logits
(`kVocabularyBoost` in transcribe.cpp). The bonus does not apply to the first token of a term. Thus
the model must start the word itself: the list corrects the spelling of a word that the audio
holds, it does not add a word that the audio does not hold. Put only the words that the model
writes incorrectly: a word that the model writes correctly (`Claude`, `Steam`) adds nothing.

The text correction also replaces a word that resembles a term of 6 letters or more. Put `!` after
a term that is near a common word: the exact form and the variants still correct, but the
resemblance does not. Without `!`, `terrain` becomes `Terraria` and `berline` becomes
`Berlin Est`:

```
Terraria!
Berlin Est! = Berlest
```

To find these collisions, compare each term with a French dictionary: the rule is the same first
letter and at most one change for each 4 letters of the term.

At the start, the service verifies that the model supports a vocabulary. A model with no
transducer head (CTC) stops the service with an explicit cause.

### Environment variables

| Variable | Default | Function |
|---|---|---|
| `NATS_URL` | `nats://localhost:4222` | The address of the NATS broker. |
| `STT_LANGUAGE` | `fr-FR` | The transcription language. Set `auto` for the language detection. The service adapts the value to the table of the model (`fr-FR` becomes `fr` for Parakeet). |
| `STT_MODEL_PATH` | `model/parakeet-tdt-0.6b-v3/parakeet-tdt-0.6b-v3-Q8_0.gguf` | The path of the GGUF model. |
| `STT_VOCABULARY_PATH` | `config/VOCABULARY.txt` | The path of the vocabulary file. |
| `STT_DRAFT_SILENCE_MS` | `192` | The length of the pause that gives a draft transcription (see "Draft transcription"). `0` disables the drafts. |
| `STT_LEAD_IN_MS` | `300` | The digital silence before each segment (see below). Change it to measure, not in operation. |
| `RAW_AUDIO` | not set | Set it to `1` or `true` to publish the raw audio on `io.user.speak.raw` and to skip the transcription. |
| `ORT_DYLIB_PATH` | found automatically | The path of `libonnxruntime.so`. The service asks the `onnxruntime` package of `$VIRTUAL_ENV`, then of the `venv/` of the repository, then of `python3`. Without the library, Silero VAD blocks at the first frame, and the service hears nothing. |

The `--discord` flag does not select the raw mode. Without `RAW_AUDIO`, the Discord mode
transcribes.

### Start

```bash
cargo run --release                 # local microphone
cargo run --release -- --discord    # no local microphone; per-speaker PCM from io_discord
```

The `--discord` flag stops the local microphone capture for that run. The service subscribes to
`io.discord.voice.frame`.

### Behaviour on a fault

The service stops with the code 1 and an explicit cause when it cannot hear. It does not continue in
silence. A background thread that cannot do its work writes two lines and stops the process:

```
FATAL — le fil STT ne reçoit plus les segments : channel closed
io_oreilles s'arrête : sans ce composant le service n'entend plus rien.
```

| Fault | Result |
|---|---|
| NATS is absent | code 1, `Failed to connect to NATS` |
| `STT_MODEL_PATH` is wrong | code 1, `Failed to load the STT model from …` |
| The model has no vocabulary support | code 1, `the model … does not support a vocabulary` |
| `ORT_DYLIB_PATH` is wrong | code 1, `ORT_DYLIB_PATH points at '…', which is not a readable file.` |
| A VAD, STT or Discord thread stops | code 1, `FATAL — …` with the cause |

The service verifies `ORT_DYLIB_PATH` itself, before the first use. The `ort` crate gives no error
on a wrong path: it blocks for ever, and the service stays alive, connected to NATS, and deaf.

Give the service to a supervisor that restarts it (systemd, Docker with `restart: unless-stopped`).
A stop is a fault to read in the log, not a state to accept.

See `docs/audits/io_oreilles-2026-09-07.md`, finding F5.

### GPU (CUDA)

The GPU is the condition to use the voice mode.

```bash
cargo build --release --features cuda
```

The command builds transcribe.cpp and ggml with CUDA. The first build takes approximately 5
minutes. Two settings apply:

- `.cargo/config.toml` sets `CUDAARCHS = "120"` (Blackwell, RTX 50xx). CMake compiles the CUDA
  kernels for this architecture only. For a different card, change the value.
- `build.rs` links `cudart`, `cublas`, `cublasLt` and the CUDA driver. The link manifest of
  `transcribe-cpp-sys` does not give them in a static build: without `build.rs`, the link fails
  with `undefined symbol: cudaFree`. `CUDA_PATH` gives the toolkit (`/opt/cuda` by default).

Without the `cuda` feature, the binary stays on the CPU. transcribe.cpp selects the backend at the
start: the log line `STT model: parakeet (…) on backend CUDA0` gives it.

### Silence before the segment

The service adds **300 ms** of digital silence before each segment (`DEFAULT_LEAD_IN_MS` in
`src/stt.rs`, `STT_LEAD_IN_MS` to measure a different value with no new build). Nemotron loses the
first word when less than approximately 300 ms of audio comes before it, and the preroll of the
VAD gives 224 ms only: `Aletheia, dit bonjour` became `dit bonjour`. With Parakeet, on 280 Discord
clips that start with no silence, 0 ms gives 9.4 % WER against 9.5 % at 300 ms, but it sometimes
cuts the attack of the first word. The value stays at 300 ms.

Measured on 7 cuts of a segment that starts with this word, and 5 cuts of the single word `Bon.`:

| Silence added | First word kept | `Bon.` transcribed |
|---|---|---|
| 0 ms | 2/7 | 5/5 |
| 150 ms | 3/7 | 5/5 |
| 250 ms | 6/7 | 4/5 |
| 300 ms | 7/7 | 4/5 |
| 500 ms | 7/7 | 3/5 |

A long silence makes the decoder lose a short isolated word. 300 ms is the compromise. The cost is
1 ms or less. The corpus is synthetic and small: measure again on a real voice.

### Minimum speech duration

A segment that holds less than **256 ms of speech** does not go to the STT model. The service writes
`Speech discarded` in the log and continues.

Whisper, the model before Nemotron, always gave a text. For a sound that is too short, this text was an invention: `Merci.`,
`Salut !` or `Merci d'avoir regardé cette vidéo !`. The service published these texts on
`io.user.speak`, because the only filter was an empty text. The entity then answered to a cough.

The limit is 8 VAD frames of 512 samples. The service counts only the frames above the speech
threshold, not the length of the segment. Thus a pause in the middle of a word does not change the
decision. The shortest real word of the bench corpus ("Bon.") holds 13 frames, thus it stays.

To change the limit, change `MIN_SPEECH_FRAMES` in `src/segmenter.rs`. Read the `Speech discarded`
lines of the log first: they give the frame count of each rejected segment.

See `docs/audits/io_oreilles-2026-09-07.md`, finding F1.

### Long turns of speech

The measurements of this section come from Whisper, a previous model. Whisper read
windows of 30 s. A segment of 95 s became 4 windows in one batch: 604 ms and
2306 MiB, and the model lost words at each joint of the windows. With Parakeet, the cut at 25 s
stays: it limits the memory and the time of one transcription.

The service thus cuts the audio at **25 s** and gives each part to the model immediately. It does not
publish these parts. It keeps the text, and it publishes one message on `io.user.speak` when the
person stops to speak. The parts are joined with a space.

Two reasons for this:

- The entity must not answer half a sentence. To publish a part of 25 s makes Aletheia speak while
  the person continues, and she does not have the full statement.
- The transcription of the first parts happens during the speech. Thus only the last part is between
  the end of the speech and the message.

Measured on a monologue of 95 s, with `STT_LANGUAGE=fr`:

| | One segment (before) | Parts of 25 s (after) |
|---|---|---|
| Windows of 30 s in one batch | 4 | 1 |
| Time after the person stops | 658 ms | **256 ms** |
| VRAM peak | 2306 MiB | **1602 MiB** |
| Text | 2096 characters | 2151 characters |

The cut goes to the most recent pause of the buffer, if this pause is above 15 s. Thus the part ends
on a silence and no word is cut. If the person made no pause, the cut is flat and the service keeps
500 ms for the next part, thus the cut word is complete in that part. The joint can then repeat a
fraction of a word.

The limits are `MAX_CHUNK_SAMPLES`, `MIN_CHUNK_SAMPLES` and `HARD_CUT_OVERLAP_SAMPLES` in
`src/segmenter.rs`.

See `docs/audits/io_oreilles-2026-09-07.md`, finding F2.

### Draft transcription

A turn ends after 21 silent frames of the VAD (672 ms). The service uses this time. After
`STT_DRAFT_SILENCE_MS` of silence (192 ms, 6 frames), it transcribes a copy of the turn and
publishes the text on `io.user.speak.draft`.

The service adds digital silence (zeros) to the copy until its silence tail is 21 frames long, as
in a final segment. If no speech follows, the draft and the final segment have the same length.
The final segment does not get these zeros.

The zeros make the draft text equal to the final text more often. Measured on 144 clips of real
speech with a real tail of 672 ms or more (2026-12-25). "Normalized" ignores the punctuation and
the case.

| Draft buffer | Draft text = final text, exact | Normalized |
|---|---|---|
| 192 ms of real tail, no zeros | 31 % | 42 % |
| 192 ms of real tail + 480 ms of zeros (default) | 70 % | 75 % |
| 448 ms of real tail + zeros | 81 % | not measured |

A longer real tail gives a better match, but the draft comes later.

The draft does not change the final behaviour. The end-of-turn rule is the same. The service
transcribes the full final segment again and publishes it on `io.user.speak`.

| Rule | Behaviour |
|---|---|
| Number | One draft for each pause. A new pause after new speech gives a new draft. |
| Short sound | A turn with less than 256 ms of speech gives no draft. |
| Long turn | After a forced cut, the draft holds the held text of the turn, then the text of the new audio. |
| Value | The service rounds the value up to a full frame of 32 ms. The maximum is 19 frames (608 ms). |
| Priority | The service drops a draft when a newer segment waits in the queue, or when the queue is full. |
| Fault | A failed draft gives a log line only. |
| Voice activity | A draft publishes no `io.user.voice.activity`. |
| Raw mode | `RAW_AUDIO` gives no draft. |

A draft is best effort. Its text can differ from the final text. Do not use it as a user message.

One thread transcribes all the segments. In the Discord mode, a draft of one speaker that is in
transcription delays the segment of a different speaker by the time of this transcription.

The delay is `DEFAULT_DRAFT_SILENCE_FRAMES` in `src/segmenter.rs`.

### Audio before the first word

The segment starts **224 ms before** the first frame that the VAD calls speech.

Silero needs a moment to pass its threshold. With room tone and a word that starts with a consonant,
it fires 1 to 5 frames after the true start of the word (median 2, worst case 160 ms at −24 dB).
This audio holds the attack of the first word, and the model needs it (measured with Whisper): with 200 ms removed,
`J'ai lancé le benchmark` becomes `et lance le…`.

Measured on 20 segments with room tone at −36 dB, with and without this audio: 4 segments give a
different start, 2 of them become correct, and 0 become worse. On clean audio with no room tone, it
changes nothing, because Silero fires on the same frame as the word.

The service keeps these frames also when it hears nothing. They are not speech, thus they do not
count in the minimum speech duration above: a cough stays rejected.

The limit is `PREROLL_FRAMES` in `src/segmenter.rs`.

See `docs/audits/io_oreilles-2026-09-07.md`, finding F4.

### Quantization

The file is quantized in **Q8_0** on disk. The quantization of the file is the quantization of the
computation: there is no compute type to select. On Nemotron, Q8_0 and F16 give the same accuracy
on real French speech (see "Real speech"). To use a different quantization, download the file and
set `STT_MODEL_PATH`.

### STT benchmark

```bash
cargo run --release --features cuda --bin bench_stt -- --dir /path/to/wavs
cargo run --release --features cuda --bin bench_stt -- --dir /path/to/wavs --vocabulary ''
```

The bench uses `src/stt.rs`, the module of the service: same model, same locale
(`STT_LANGUAGE`), same silence before the segment, same vocabulary. The build gives the device.

| Option | Default | Function |
|---|---|---|
| `--dir` | — | The directory of the 16 kHz mono WAV files. |
| `--model` | the Q8_0 GGUF | The path of the model. |
| `--vocabulary` | `config/VOCABULARY.txt` | The vocabulary file. `''` measures with no vocabulary. |
| `--repeats` | 3 | The number of measurements for each file. |
| `--transcripts` | — | A TSV file. The bench writes `file<TAB>text` for each file, with the full text, for a WER calculation. |

Measured on 8 French segments (27.6 s of audio) that Audio8 (`io_voix`, voice Unicorn) made from
sentences with the names of the vocabulary, on an RTX 5070 Ti, 3 measurements for each file:

| Configuration | Median | p90 | Max | Real-time factor | VRAM |
|---|---|---|---|---|---|
| Nemotron Q8_0, vocabulary of 4 terms | 77 ms | 81 ms | 108 ms | 0.021× | 1074 MiB |
| Nemotron Q8_0, no vocabulary | 72 ms | 74 ms | 78 ms | 0.020× | — |

A campaign on the 81 Gold clips of "Real speech" (617 s of real Discord speech, segments of 1 to
21 s), 3 measurements for each file, the default vocabulary, the two models one after the other.
The VRAM is the peak of the bench process:

| Configuration | Median | p90 | Max | Real-time factor | VRAM |
|---|---|---|---|---|---|
| Parakeet TDT v3 Q8_0 | 78 ms | 151 ms | 219 ms | 0.012× | 1160 MiB |
| Nemotron 3.5 Q8_0 | 201 ms | 427 ms | 1025 ms | 0.032× | 1170 MiB |

A second campaign, with Discord at 200 % of the CPU, gives 117 to 135 ms as the median: the greedy
RNN-T decoder runs a loop of small steps, and the load of the CPU moves it. Compare only inside one
campaign. The VRAM is the process of the service in operation, from `nvidia-smi`.

On this corpus, the vocabulary and its text correction change the names as follows:

| Said | No vocabulary | With `config/VOCABULARY.txt` |
|---|---|---|
| Salut Aletheia | Salut à l'étéa | Salut Aletheia |
| Aletheia, dis bonjour | Aletia, dit bonjour | Aletheia, dit bonjour |
| Beyou rejoint | Beyu rejoint | Beyou rejoint |
| Est-ce que Milo t'a parlé | Est-ce que Milot a parlé | Est-ce que Milo a parlé |
| DaerDestructor a gagné | Daelir Tortura a gagné | Daer Tortura a gagné |

`DaerDestructor` needs its variants (`DaerDestructor = Daer Tortura, Ader et Teftora`): with them,
the 8 segments give the 8 names correctly. The voice is synthetic. Read the `Transcribed` lines of
the log with a real voice to find the real variants.

#### Real speech: quantization, model and vocabulary (2026-12-16)

Measured with `--transcripts` and a WER script, on three sets of French speech:

- **Gold**: 81 Discord clips that a human checked, from the voice dataset of the RiPiGik project.
- **Tier A**: 199 Discord clips of the same dataset where Whisper and Parakeet (NeMo) agree.
- **FLEURS**: the 289 clips of the `fr_fr` dev split of FLEURS (read speech).

The references of Gold and Tier A come from Whisper and Parakeet, thus they favor these models.
FLEURS is independent. The WER ignores the fillers (`euh`, `hein`) and the repeated words, because
Nemotron writes them and the references do not. No vocabulary in the first table.

| Model | Gold | Tier A | FLEURS fr | Empty texts (Gold + Tier A) |
|---|---|---|---|---|
| Nemotron 3.5 Q8_0 | 29.7 % | 23.2 % | 9.3 % | 16 of 280 |
| Nemotron 3.5 F16 | 29.5 % | 24.1 % | 9.4 % | — |
| Parakeet TDT 0.6B v3 Q8_0 | 9.8 % | 2.7 % | 5.0 % | 0 of 280 |

The Q8_0 quantization does not decrease the accuracy: F16 is better on one set and worse on two.
Nemotron gives an empty text for some clips of 1 to 8 s. A different silence before the segment
changes which clips are empty, and a gain to -20 dBFS does not repair them. Parakeet TDT v3 runs
with the same code: the service is now on Parakeet.

The vocabulary of `config/VOCABULARY.txt` (27 terms), against no vocabulary:

| Model | Names, 23 real clips | Names, 36 synthetic clips | WER Gold | WER FLEURS |
|---|---|---|---|---|
| Nemotron 3.5 Q8_0 | 17 → 21 | 11 → 14 | 29.7 → 29.7 % | 9.28 → 9.29 % |
| Parakeet TDT v3 Q8_0 | 20 → 22 | 10 → 19 | 9.8 → 9.5 % | 4.95 → 4.95 % |

The synthetic clips come from Kokoro (`ff_siwis`), which does not say the foreign names
correctly: use them as a trend only. With Parakeet, the vocabulary changes no FLEURS text. With
Nemotron, it changes 10 FLEURS texts and some words that are not terms (`gifs` becomes `Jifs`):
the boost of Nemotron also operates outside the terms.

#### Previous model: Whisper (CTranslate2)

Measured on 20 French segments (62.7 s of audio), on an RTX 5070 Ti, with `STT_LANGUAGE=fr`, and
3 measurements for each file. The VRAM column is the peak of the process alone, from `nvidia-smi`.
The four rows come from one campaign, one after the other:

| Model | Compute type | Language | Median | p90 | Max | Real-time factor | VRAM |
|---|---|---|---|---|---|---|---|
| `large-v3-turbo` | int8_float16 | `fr` (the default) | **102 ms** | 109 ms | 113 ms | 0.032× | 1602 MiB |
| `large-v3-turbo` | int8_float16 | `auto` | 181 ms | 191 ms | 194 ms | 0.058× | 1602 MiB |
| `large-v3-turbo` | float16 | `fr` | 111 ms | 119 ms | 141 ms | 0.036× | 2658 MiB |
| `whisper-small` | int8_float16 | `fr` | 68 ms | 83 ms | 87 ms | 0.021× | 770 MiB |

The language detection is one more pass of the encoder for each segment. It costs **79 ms**, which
is 44 % of the transcription time. This is the reason for the default value `fr`.

`large-v3-turbo` costs 34 ms and 832 MiB more than `small`. It has the encoder of `large-v3` (32
layers) but only 4 decoder layers, thus it stays far from the cost of the full `large-v3`. The int8
weights save 1056 MiB and 9 ms against float16.

The beam size is not a control here. A measurement at `beam_size = 1` gives 0 MiB and 3 ms, because
the turbo model has only 4 decoder layers and the answers are short. Keep the default of 5.

Compare only inside one table. The absolute values move approximately 10 % between two sessions,
with the clock state of the GPU. Inside one campaign, three measurements of the same configuration
stay in 1 % (101.5, 101.5 and 100.9 ms).

An older measurement on 28 real segments (61.9 s), with `whisper-small`, gives 10038 ms as the
median on the CPU (OpenBLAS, 16 threads), which is 4.64 times the real time. The CPU is not usable
for a conversation.

Whisper filled each segment to a window of 30 s. Thus the length of the segment had almost no effect
on the cost. Parakeet encodes the real length of the segment.

These times are not in the 300 ms end-to-end budget. `io.user.speak` is an ingress point of the
benchmark graph, thus the budget starts after the transcription. The VAD adds 600 ms of silence
before the transcription starts (`SILENCE_FRAMES_TO_END` in `src/segmenter.rs`).

## 📁 Source files

| File | Function |
|---|---|
| `src/main.rs` | Audio capture, mode selection, transcription and publication. |
| `src/stt.rs` | The STT model (transcribe.cpp), the locale and the silence before the segment. |
| `src/vocabulary.rs` | The vocabulary file, its reload and the correction of the text. |
| `config/VOCABULARY.txt` | The words that the model must recognize. |
| `build.rs` | The CUDA links of the GPU build. |
| `src/segmenter.rs` | The VAD segmentation, with a key for each audio source. |
| `src/discord_audio.rs` | The Discord frame decoding and one pipeline for each speaker. |
| `src/bin/bench_stt.rs` | The STT benchmark. |

## 🧪 Tests

```bash
cargo test
```

The tests cover the mode selection, the construction of the transcription event, the WAV header, the
stereo to mono downmix of the Discord audio, and the VAD segmentation of `src/segmenter.rs`: the start and the
end of a segment, the discard of a burst too short to be a word, the forced cut of a long turn, and
the preroll. They cover the drafts: one for each pause, none for a cough, the length of the draft, the same
final segment with and without drafts, and the priority of a real segment in the queue. They also cover
`SpeakerPipeline::flush`, which closes the turn of a speaker who left.
The tests of `src/vocabulary.rs` cover the file format, the reload of the file, and the correction
of the text: the variants, the near forms of a long term, and the ordinary speech that must stay
the same. The tests do not load the model. `cargo test --features cuda` compiles the GPU build.

The toolchain of this machine is in `/mnt/forge/.rustup`. A shell that does not read `~/.zshrc`
must set `RUSTUP_HOME=/mnt/forge/.rustup` and `CARGO_HOME=/mnt/forge/.cargo`, or `rustup` finds no
toolchain.

## 🔌 NATS interface

- **Publishes on:** `io.user.speak` (transcript, with `speaker` in the Discord mode),
  `io.user.speak.draft` (best-effort transcript during a pause),
  `io.user.speak.raw` (only with `RAW_AUDIO`), `io.user.voice.activity` (start and end of each turn of speech)
- **Subscribes to:** `io.discord.voice.frame` (only with `--discord`)
