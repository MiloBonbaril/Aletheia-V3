# The answers go back by their channel

Aletheia answered on all the outputs at the same time. When a friend spoke in the Discord voice
channel, `io_voix` said the answer, and the text cog of `io_discord` also wrote it in the text
channel. A voice conversation filled the text channel. Ticket 0004 asks for a destination on each
message.

**Each interaction has a channel: `text`, `voice` or `broadcast`.** The cortex knows the ingress
topic, thus the cortex sets the channel: `text` for `io.user.msg.text`, `voice` for
`io.user.speak`, `io.user.speak.raw` and `limbic.proactive.trigger`. A publisher can ask for a
different channel with the optional `channel` field.

**The lobe_frontal decides the destination, and the outputs filter.** The lobe_frontal copies the
destination on each fragment of `lobe.fragment_stream`. `io_voix` ignores a `text` fragment. The
text cog of `io_discord` ignores a `voice` fragment. A fragment with no `channel` goes to all the
outputs, thus a service that is not up to date keeps the old behavior.

**`BROADCAST_OUTPUT` is the "broadcast" parameter of the ticket.** In the `.env` of the
lobe_frontal, `BROADCAST_OUTPUT=true` sends each answer to all the outputs. A publisher can also
send one message with `channel: broadcast`.

**The LLM knows the channel.** The lobe_frontal puts the tag `[vocal]` or `[écrit]` after the time
stamp of the user message, and in the history. The `<channels>` section of the system prompt
explains the tags: a voice message comes from a transcription that can contain errors, and a voice
answer is spoken, thus it must sound spoken. `synth/` writes the same tags.

**The queue does not wait for a voice that does not come.** A `text` answer has no
`io.voice.speak.end`. The lobe_frontal opens its queue after the last fragment, and `io_yeux` ends
its pause after the last fragment.

**Considered options:**

- One fragment topic for each channel (`lobe.fragment_stream.text`, `.voice`). Rejected: each
  subscriber and the benchmark graphs change, and `broadcast` needs two publications.
- The outputs decide from `cortex.interaction.started`. Rejected: the queue of the lobe_frontal
  answers the last message of a batch. Only the lobe_frontal knows which message it answers.

**Consequences:**

- A text message gets no voice answer. To measure the full path of the `E2E` graph from a text
  message, set `BROADCAST_OUTPUT=true` or send the message with `channel: broadcast`.
- The chat tab of `terminal` is a supervision window. It shows all the answers, and it marks the
  answers of the `voice` channel.
- The fine-tuned models learned the prompts with no tag. The next `synth/` run gives data with the
  tags.
