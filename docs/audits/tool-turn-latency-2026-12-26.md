# Audit: the voice turns that call a tool — 2026-12-26

Date: 2026-12-26. Mode: measurement, then correction. This report follows section 3.2 of
`docs/audits/pipeline-latency-2026-12-25.md`: some voice turns took 291 to 491 ms, and the cause was
not proven.

## 1. Result

- The cause is proven: a tool call needs a second inference. `get_from_memory` is not the only one:
  `set_mood` and `save_to_memory` have the same cost.
- The median time from `io.user.speak` to the first sound goes from 325 ms to 159 ms for a turn with
  a tool.
- It goes from 57 ms to 43 ms for a turn with no tool.

## 2. Method

- **Hardware:** RTX 5070 Ti, 16 GB. No game and no other model on the GPU.
- **Chain:** `cortex`, `hippocampe` on a disposable database, `lobe_frontal`, `io_voix`, and
  `llama-server` with the options of `llama-server-aletheia-qwen-dpo`. All of it is in an isolated
  network, thus nothing goes to the live bus or to the real memory.
- **Input:** the bench plays `io_oreilles`: a draft, then the same final text 480 ms later. The
  sentences and the memories are invented. The bench does not include the transcription.
- **End point:** the first `io.voice.speak.chunk` with audio.
- **Order:** before, after, before, after. Each pass has 32 turns: 16 of a set that calls for tools,
  and 16 of a mixed set.

## 3. Measurements

| Turns | Before | After |
|---|---|---|
| With a tool: median | 325 ms (n=27) | 159 ms (n=28) |
| With a tool: 90th percentile | 376 ms | 261 ms |
| With a tool: maximum | 396 ms | 297 ms |
| With no tool, mixed set: median | 57 ms (n=28) | 43 ms (n=28) |
| With no tool, mixed set: maximum | 121 ms | 48 ms |

- The first row counts the tool set only. The mixed set has 4 more turns with a tool on each side:
  308 ms before, 108 ms after.
- The two passes of each version agree: 318 and 334 ms before, 156 and 159 ms after.
- One turn of the first pass before the change gave no sound to measure. It is not in the table.
- The second step came from the draft in 28 of 32 turns with a tool. The 4 other turns call
  `save_to_memory`.
- The generation speed does not change (200 tokens/s on a fixed prompt, before and after).

## 4. Corrections

1. **The draft starts the second step.** It does this when it knows the result of the tool with no
   side effect: a read of the memory, or the fixed answer of `set_mood`. The turn runs `set_mood` for
   real. It takes the second stream only if the messages are strictly the same.
2. **The memory of llama-server stays in the process.** The model is recurrent, thus llama-server
   copies its state (57 MiB) two times for each prompt. glibc mapped new pages for each copy.
   `GLIBC_TUNABLES` in `services.toml` prevents this. The prefill of a short prompt goes from
   approximately 66 ms to 35 ms. The process uses approximately 145 MB more RAM.
3. **The TUI groups its writes.** One write for each token drew the panel again for each token. An
   adopted draft gives all its tokens at the same time: for 80 tokens, the draws took 20 ms before the
   change, and 0.2 ms after it.

The table of section 3 measures the three corrections together.

## 5. Limits

- Each draft of the bench has the text of the final message. On real clips, this is true in
  approximately 70 % of the cases. In the other cases, the turn does not gain the second step.
- `save_to_memory` and `play_sound` stop the draft at its first step, because they have an effect.
- A discarded draft can send a memory read for nothing. This read changes nothing.
- A real Discord voice channel is not tested.

## 6. Open point for the operator

The system prompt asks for `set_mood` at the same time as the answer. In the bench, the model always
calls it alone first. A training that joins the two removes the second inference.
