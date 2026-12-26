# The console draws Aletheia itself, from a light copy of the live model

The `Services` tab of `services/terminal` is now a scene: Aletheia is in the middle, and each service
is a silk on the ring around her, with a nerve that goes to the organ that it runs. She sleeps when
all the services are stopped, she wakes up with them, and she speaks when an answer arrives.

She must thus be visible when `io_visage` is stopped, because the scene shows precisely that state.
The frame of ADR 0009 cannot do it: the page in the frame comes from the avatar server.

**`portrait.py` copies the live model and its engine** from `../2D_Aletheia` into
`services/terminal/web/aletheia/`. It reduces the images, from 13 MB to 1 MB, because the GPU belongs
to the models. The daemon calls it at its start, and it builds the copy only when a source is newer.
The copy is not in git: `../2D_Aletheia` stays the only source of the engine and of the model
(ADR 0007).

**The portrait is not a renderer.** It does not connect to `/ws`, it does not count as a renderer, and
it reads no topic of the bus. Its mood comes from the state snapshot and from the messages that the
`Chat` tab already receives, thus ADR 0004 does not change. OBS shows the page of `io_visage`, as
before.

**The portrait is never necessary.** With no sibling repository, no Pillow or no WebGL 2, the console
shows a still picture (`web/brand/aletheia.webp`) and all the commands stay available. The same
applies when the engine raises an error, or when the browser loses its WebGL context because the
models took all the memory of the GPU.

**Considered options:**

- The frame of ADR 0009 in the scene. Rejected: it shows nothing while `io_visage` is stopped, and a
  frame cannot be transparent above the scene and give its canvas to another tab.
- The daemon serves the files of `../2D_Aletheia` directly. Rejected: the full images take four times
  more VRAM, and a console on a machine without the sibling repository has no portrait at all.
- A video or a sprite sheet. Rejected: she must follow the pointer, change her mood and move her lips
  on a text that nobody knows in advance.

**Consequences:** a change of the model or of the engine appears in the console at the next start of
the daemon, or after `python portrait.py`. The engine is loaded as a module, thus a change of its
interface (`Avatar.load`, `command`, `renderer.view`) can break the portrait: the console then shows
the still picture and writes the reason in the browser console. The `Avatar` tab of ADR 0009 keeps
the frame, one click away from the portrait.
