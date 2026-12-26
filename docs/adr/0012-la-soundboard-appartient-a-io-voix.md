# The soundboard belongs to io_voix, and the tool exists only while io_voix is alive

Aletheia can play short sounds (memes, the Skype ringtone) with the `play_sound` tool. The operator
switches the sounds on and off to save tokens. The tool must exist only when a voice can play it.

**`io_voix` owns the soundboard.** It already owns the audio queue, for the local playback and for
Discord. `services/io_voix/config/SOUNDBOARD.toml` declares the sounds, and
`services/io_voix/sounds/` holds the files. `io_voix` reads the file again when it changes.

**`io_voix` announces the sounds on `io.voice.soundboard.state` every 5 s.** The lobe_frontal has no
configuration of its own. It adds `play_sound` to the tools when an announcement has at least one
sound. It removes the tool after 15 s with no announcement. One rule thus covers a stop, a crash and
a soundboard that is off: no announcement or an empty one, no tool, no token.

**A sound is a fragment.** The lobe_frontal publishes it on `lobe.fragment_stream` with a `sound`
field and an empty `text`. The sound thus keeps its place between two sentences. `io_voix` puts it in
the queue of the voice, and `io_discord` plays its chunks with no change. The end of the answer
(`io.voice.speak.end` with `is_last`) also stays correct.

**One tool, not one tool for each sound.** The sounds are the values of one `enum`, with one line of
description each. Ten sounds cost 326 tokens (measured on Qwen3.5 4B, 2026-12-26), on a prompt of
2445 tokens.

**A written request plays in the voice channel.** ADR 0010 says that a written answer is never
spoken. This stays true for the text. A sound is an action, as `set_mood` is.

**Considered options:**

- A separate topic for the sounds. Rejected: `nats-py` runs one task for each subscription, thus a
  sound can pass before the sentence that announces it.
- The soundboard in the lobe_frontal, with a request to `io_voix` before each turn. Rejected: it adds
  latency to each turn.
- A switch in the `.env` of the lobe_frontal. Rejected: it needs a restart, and it does
  not follow the state of `io_voix`.

**Consequences:**

- A change of the sounds changes the start of the prompt. The cache warm-up runs again.
- The tool stays in the prompt for a maximum of 15 s after `io_voix` stops. A call in this window
  plays nothing.
- The audio files are not in git: they have copyright owners, and this repository is public. A new
  clone has the list but no file, and `io_voix` does not announce a sound that has no file.
- The fine-tuned models learned four tools. The current model calls `play_sound` correctly in a hand
  test, but `synth/` does not generate this tool.
