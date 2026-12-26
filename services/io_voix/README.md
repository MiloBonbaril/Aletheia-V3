# 🔊 I/O Voix (TTS)

This service gives a voice to the VTuber. It is written in **Python**.

## 🎯 Functions

- It subscribes to the text fragments of the lobe frontal (`lobe.fragment_stream`).
- It synthesizes a continuous audio stream with **Audio8 TTS Preview 0.6B** (Apache-2.0, 44.1 kHz).
- It sends the audio to the default output device, or to a virtual audio cable such as VB-Cable. It
  plays the fragments one after the other with no interruption.
- It publishes the audio of each fragment on `io.voice.speak.audio`, one WAV for each fragment. The
  avatar uses it. The last fragment of an answer always gives a message, with an empty `audio` if it
  has no text.
- With `MUTE_LOCAL_PLAYBACK`, it also publishes each chunk on `io.voice.speak.chunk` as soon as the
  chunk is synthesized. The Discord bridge plays these chunks, thus the audio starts before the end
  of the fragment. One publisher task keeps the order. Each fragment ends with a closing message
  (`is_final`), also when the synthesis fails.
- It publishes the time references `io.voice.speak.start` and `io.voice.speak.end` **only when it
  plays the sound itself**. With `MUTE_LOCAL_PLAYBACK`, the player (`io_discord`) publishes them.
  The `lobe_frontal` waits for `io.voice.speak.end` with `is_last` before it answers the next
  message, thus this event must come at the true end of the speech.

## 🧠 Why the service streams each fragment in chunks

Audio8 is autoregressive. It makes the speech frame by frame, at 21.5 frames per second. Kokoro, the
previous engine, made the full fragment in one pass. The cost is now proportional to the length of
the speech: a fragment of 4 seconds needs approximately 1.4 seconds of synthesis. If the service
waits for the full fragment, the time to first audio goes above 2 seconds.

`engine.py` thus gives the audio in chunks. The first chunk is short, because it sets the time to
first audio. The next chunks become longer, because the cost of the decode increases with the length
of the speech. The default sizes are 3, 4, 5, 8, 16, 32, then 64 frames. With a first chunk of 3
frames, the time to first audio is 36 ms (measured).

The decoder of the codec is fully causal. The service decodes the frames from frame 0 each time, and
sends only the new tail. The part that is already played does not change, thus the joint between two
chunks is clean. The service needs no cross-fade.

### One prefill for each fragment

The engine has its own copy of the generation loop of `model.generate`. The loop keeps its state from
one chunk to the next chunk. Thus the service prefills the prompt one time only for each fragment.

The start of the prompt is the same for all fragments: the instruction and the reference voice (320
columns with the default voice). The service prefills this part one time at the start. For each
fragment, it computes only the last 96 columns again. 96 columns hold approximately 300 characters of
text. A longer text uses a full prefill, which adds approximately 11 ms.

### Two manual CUDA graphs

In eager mode, the prefill costs 20 ms for 2 columns and for 338 columns, because the kernel launches
set the cost. The decode of a short chunk costs 10 ms for the same reason. The engine captures the two
operations in CUDA graphs (`torch.cuda.CUDAGraph`). A graph replays the same kernels as eager mode,
thus the prefill output is bit for bit the same as eager mode at the same width. The decode of 2
frames differs from eager mode by 0.004 at most on the samples. The joint between two chunks already
differs by 0.02 to 0.04. The prefill costs 9 ms and the first decode 3 ms. Do not use
`torch.compile` for the prefill: it measures 100 to 300 ms with these INT8 weights.

### Measurements

All the measurements in this section use the previous default sizes: 2, 3, 5, 8, 16, 32, then 64
frames.

Measured on an RTX 5070 Ti with no other load, with INT8 weights, for one fragment of 4.1 seconds:

| Chunk | Arrives at | Gives | Buffer margin |
|---|---|---|---|
| 0 | **28 ms** | 93 ms | — |
| 1 | 62 ms | 139 ms | +59 ms |
| 2 | 112 ms | 232 ms | +148 ms |
| 3 | 185 ms | 372 ms | +308 ms |
| 4 | 320 ms | 743 ms | +544 ms |
| 5 | 583 ms | 1486 ms | +1025 ms |

Time to first audio of `stream_fragment`, 12 fragments for each sentence:

| Sentence | Before: median / maximum | After: median / maximum | Real-time factor after |
|---|---|---|---|
| Short (1.1 s of speech) | 94 / 99 ms | **27 / 28 ms** | 0.22 |
| Medium (3 s) | 94 / 97 ms | **27 / 28 ms** | 0.19 |
| Long (9 s) | 117 / 143 ms | **28 / 28 ms** | 0.18 |

The smallest buffer margin is +51 ms on 102 fragments. With a synthetic load that uses the GPU half
of the time, the time to first audio is 33 to 35 ms, the real-time factor is 0.23 to 0.28, and the
smallest margin is +47 ms.

A first chunk of 1 frame gives 19 ms, but the margin goes down to 11 ms. It is too small for a GPU
that also runs the LLM.

The warmup decodes each length from 1 to 68 frames one time. cuDNN needs approximately 20 ms more for
each new length. The warmup needs approximately 6 seconds with a warm Inductor cache.

The process VRAM goes from 2128 MiB to 2278 MiB, because of the two manual graphs.

The measurement through NATS to `io.voice.speak.start` was not done again after this change.

## ⚙️ Configuration and start

```bash
pip install torch --index-url https://download.pytorch.org/whl/cu130   # CUDA wheel first
pip install -r requirements.txt
python main.py
MUTE_LOCAL_PLAYBACK=1 python main.py   # no local playback, NATS only
```

The service downloads the model (approximately 1.3 GB) into `models/audio8-tts-0.6b/` at the first
start. The revision is pinned in `engine.py`, because the model runs with `trust_remote_code=True`.
The NATS address is in the source code. The service does not read `NATS_URL`.

The first start compiles the CUDA graphs. This needs approximately 90 seconds. The next starts need
approximately **6 seconds**, because the Inductor cache keeps the result. The warmup does this work before the
first fragment.

`engine.py` puts that cache in `models/.inductor-cache` (approximately 100 MB). This is deliberate:
PyTorch puts it in `/tmp/torchinductor_$USER` by default, and `/tmp` is a tmpfs on most
installations. The cache disappears at each reboot, thus the 90 seconds come back each time. Set
`TORCHINDUCTOR_CACHE_DIR` to keep a different path. A new version of PyTorch or of the GPU driver
makes the cache invalid, and the 90 seconds come back one time.

### Voice — give a reference, or the voice changes at each fragment

Audio8 has no voice presets. It clones the voice of a reference recording. **Without a reference it
invents a new voice for each fragment**, because each fragment is an independent generation. This is
not a small drift. Measured on six fragments:

| | F0 standard deviation | F0 min-max |
|---|---|---|
| No reference | 22.7 % | 108-215 Hz |
| With a reference | **2.2 %** | 115-124 Hz |

108 Hz to 215 Hz is one octave: a different speaker at each sentence. With a reference the remaining
2.2 % is normal expression between sentences, not a change of voice.

Give a clean recording of 5 to 10 seconds and its exact transcript:

```bash
A8_VOICE_WAV=voice/aletheia.wav A8_VOICE_TEXT="The exact words of the recording." python main.py
```

The service encodes the reference one time at the start. The transcript must be exactly the words of
the recording: a wrong transcript makes the voice less stable.

A lower `A8_TEMPERATURE` does **not** help. At 0.4 the standard deviation is 3.1 %, the same as at
0.7 inside the noise. The reference is the control, not the temperature.

### Soundboard

Aletheia can play short sounds with the `play_sound` tool. `config/SOUNDBOARD.toml` declares them, and
`sounds/` holds the audio files. The service reads the file again in 5 s maximum, with no restart. The
`Config` tab of `services/terminal` edits it, with one switch for each sound.

```toml
enabled = true               # false: no tool, no token

[[sound]]
name = "skype"               # the name that the LLM writes
file = "skype.mp3"           # in sounds/: mp3, wav, ogg or flac
description = "sonnerie Skype, quand on te demande de chanter Skype"
enabled = true               # optional, true by default
volume = 1.0                 # optional, 1.0 by default
```

- **To add a sound:** put the file in `sounds/`, then add a `[[sound]]` block.
- **To remove a sound:** delete its block, or set `enabled = false`.
- The description goes into the prompt at each turn. Keep it short: one sound costs approximately 27
  tokens.
- The service changes each sound to mono, sets it to the level of the voice (-18 dBFS), and cuts it
  at 20 s.
- A file with an error does not stop the service: the previous list stays active, and the log gives
  the cause. The service does not announce a sound that has no file.
- `sounds/` is in `.gitignore`: the sounds have copyright owners, and this repository is public.

The lobe_frontal offers the tool only while the service announces its sounds. See
`docs/adr/0012-la-soundboard-appartient-a-io-voix.md`.

### GPU (CUDA)

The GPU is necessary. The model is autoregressive, thus the real-time factor on the CPU goes far
above 1 and the service holds no latency target. For a CPU machine, use the ONNX INT4 package of
Audio8 instead of this service.

Three optimizations are necessary, not decorative. Without them the real-time factor is 2.2:

1. **CUDA graphs** on the two hot loops. The model is limited by kernel launches, not by
   computation. This changes 93.6 ms per frame to 18.5 ms per frame.
2. **A fixed-width attention mask.** `generate()` makes the mask longer by one token for each frame.
   Without a pad before the call, Dynamo compiles again for each frame and the start never ends.
3. **KV caches that are allocated one time.** `generate()` allocates them again at each call. The
   addresses move and the captured CUDA graphs become invalid.

### INT8

`A8_QUANT=int8` is the default. Measured on an idle GPU, with the two CUDA graphs:

| Weights | Real-time factor | Peak VRAM | Cold compilation |
|---|---|---|---|
| bfloat16 | 0.27 | 2.02 GiB | **21 s** |
| INT8 | **0.21** | **1.64 GiB** | 73 s |

INT8 is 24 % faster and 380 MiB smaller. It costs 52 seconds more of cold compilation, one time,
because the quantized tensor makes the compiler work more. Set `A8_QUANT=bf16` to compare on your
own machine.

INT8 needs the CUDA graphs, and it needs one generic graph for the Fast AR. With ten specialized
graphs, or in eager mode, INT8 is **slower** than bfloat16 (122 ms per frame against 94 ms in eager).
The quantization pays only when the compiler can fuse the dequantization into the matrix product.

The peak VRAM values above come from an earlier codec setup. See the next section for the current
values.

### VRAM

Two settings in `engine.py` keep the VRAM low. Measured on an RTX 5070 Ti, after six fragments
(short and long), with a game on the GPU:

| | Process VRAM | Start peak | Median TTFA | Median real-time factor |
|---|---|---|---|---|
| Before the two settings | 4.6 to 5.3 GB | 2.94 GB | 200 to 238 ms | 0.43 to 0.55 |
| With the two settings | **2.8 GB** | **2.18 GB** | 201 to 204 ms | 0.45 to 0.47 |

The speed difference is in the noise of the measurement.

1. **`PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`.** The service decodes each fragment again
   from frame 0, thus each chunk allocates larger buffers. The default allocator of PyTorch keeps
   these blocks: 1.1 GB allocated, but up to 3.4 GB reserved. This setting gives the most gain.
2. **No codec encoder after the start.** The encoder (395 MiB) encodes the reference voice only.
   The service removes it after the reference. The decoded audio does not change.

The codec runs in bfloat16, the type of the model. Do not change it to float16: float16 is as fast
and more precise at the joint between two chunks (3.8e-3 against 4.4e-2), but cuDNN needs
approximately 300 ms for each new decode length. The cumulative decode makes new lengths all the
time. Float32 costs 250 MiB more and it is slower (122 ms against 71 ms for 200 frames).

### Environment variables

| Variable | Default | Function |
|---|---|---|
| `A8_QUANT` | `int8` | `int8` for torchao weight-only INT8. Any other value keeps bfloat16. |
| `A8_VOICE_WAV` | *(empty)* | The path of the reference recording. Empty gives the default voice. |
| `A8_VOICE_TEXT` | *(empty)* | The exact transcript of the reference recording. Necessary with `A8_VOICE_WAV`. |
| `A8_MODEL_DIR` | `models/audio8-tts-0.6b` | The directory of the model files. |
| `A8_CHUNK_SCHEDULE` | `3,4,5,8,16,32,64` | The size in frames of each chunk. The service keeps the last value for the following chunks. One frame is 46.4 ms of speech. |
| `A8_MAX_FRAMES` | `512` | The maximum number of frames for one fragment (23.8 s). |
| `A8_TEMPERATURE` | `0.7` | The sampling temperature. |
| `A8_TOP_P` | `0.9` | The nucleus sampling threshold. |
| `A8_TOP_K` | `50` | The top-k sampling threshold. |
| `MUTE_LOCAL_PLAYBACK` | `false` | Set it to `1` or `true` to stop the local playback. The service opens no `sd.OutputStream`. It publishes `io.voice.speak.audio`, but not `io.voice.speak.start` and `.end`: the process that plays the sound publishes them. |

## ⚠️ Limits

- **One fragment at a time.** The engine keeps persistent KV caches and captured CUDA graphs. Two
  fragments in parallel damage both. `main.py` uses one inference thread. Keep it.
- **The payload of `io.voice.speak.audio` is larger.** 44.1 kHz gives approximately 86 KiB of base64
  for each second of speech. The NATS limit of 1 MB comes at approximately 11 seconds of speech in
  one fragment. The lobe frontal cuts at punctuation marks, thus the fragments stay far below.
- **The generation loop is a copy.** `engine.py` copies the loop of `ArkttsModel.generate`, and it
  calls the private functions of the model. The model revision is pinned. If you change the revision,
  run `python engine.py`: it compares the codes of the two loops.
- **The cached prefill does not give the same bits as a full prefill.** bfloat16 kernels round
  differently when the width of the batch changes. The largest difference on the semantic logits is
  0.19. The top-1 token is the same, but the sampled codes of the two paths become different after
  some frames. The two paths are at the same distance from a float32 computation of the same weights
  (median 0.21 cached, 0.19 full, on 25 texts).

## 🧪 Tests

```bash
pytest tests/            # pure functions, no GPU
python engine.py         # self-check on the GPU
```

`python engine.py` checks these points:

- The loop gives the same codes as `model.generate` with the same seed and a full prefill.
- The fragments do not change the cache of the constant part of the prompt.
- The streamed signal is the same as one decode of all the codes (largest difference 0.1).
- No chunk comes too late for the playback.

It also reports the difference between the cached prefill and the full prefill.

## 🔌 NATS interface

- **Subscribes to:** `lobe.fragment_stream`
- **Publishes on:** `io.voice.speak.audio`; `io.voice.soundboard.state`; `io.voice.speak.chunk` with `MUTE_LOCAL_PLAYBACK` only;
  `io.voice.speak.start` and `io.voice.speak.end` without `MUTE_LOCAL_PLAYBACK` only. Each message
  carries the `correlation_id` of the fragment.

`io.voice.speak.audio` gives one WAV for each fragment. `io_visage` uses it. `io.voice.speak.chunk`
gives the same audio in chunks, as soon as each chunk is synthesized. `io_discord` plays these
chunks. It does not use `FFmpegPCMAudio`. See `NATS_TOPICS.md` for the two payloads.
