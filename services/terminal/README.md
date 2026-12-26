# 🎛️ Terminal (administration frontend)

The local control panel of the project.

> **Status: V0.1.** The terminal starts, stops, monitors and reads the logs of every service of the
> project. It edits the prompt files, it shows the roadmap and the GitHub issues, and it sends text
> to Aletheia. It observes one topic of the NATS bus only: see the Chat tab.

## 🎯 What it does

The service has two parts:

- The **daemon** (`main.py`) owns the processes. It starts each service in its own process group,
  it reads the output, and it samples the resources. It serves an HTTP API on `127.0.0.1:7420`.
- The **console** (`web/`) is the web interface that the daemon serves. It shows five tabs,
  `Services`, `Chat`, `Avatar`, `Kanban` and `Config`.

Read `docs/adr/0003-terminal-superviseur-de-processus-local.md` for the reasons of the design,
`docs/adr/0004-le-terminal-publie-et-ecoute-un-seul-sujet.md` for the bus access of the chat tab, and
`docs/adr/0009-le-terminal-montre-l-avatar-dans-un-cadre.md` for the avatar tab, and
`docs/adr/0011-la-console-dessine-aletheia-elle-meme.md` for the portrait of Aletheia.

## 🚀 Start

```bash
cd services/terminal
../../venv/bin/python main.py
```

Then open <http://127.0.0.1:7420>.

The daemon listens on the loopback interface only, and it has no authentication. It runs the
commands of `services.toml`, thus it must never listen on another interface. Use an SSH tunnel for
a remote access.

## ⚠️ The daemon owns the services

The daemon kills every service when it stops. The kernel enforces it: each child asks for
`PR_SET_PDEATHSIG`, thus a `SIGKILL` on the daemon kills the child too. This is a decision, not a
defect:

- It leaves no orphan process, and it frees the VRAM. `llama-server`, `io_voix` and `io_oreilles`
  each hold a part of the 16 GB of the GPU.
- A service that crashes stays dead. The console shows its exit code and its last log lines. There
  is no automatic restart, because an automatic restart hides the cause of a crash, and because a
  restart loop on the GPU gives a cascade of out-of-memory errors.

## 📋 The manifest

`services.toml` is the only source of truth. The order of the `[[service]]` blocks is the start
order.

| Field        | Function                                                                     |
| ------------ | ---------------------------------------------------------------------------- |
| `name`       | The identity of the service. It must be unique.                              |
| `group`      | The group of the service in the list of the console.                         |
| `kind`       | `process` (a child of the daemon) or `docker` (a compose stack).             |
| `cwd`        | The working directory, relative to the root of the repository.               |
| `cmd`        | The command line, as a list of arguments. `{python}` gives the venv of root. |
| `log_file`   | A log file to read in place of the output of the process.                    |
| `rebuild`    | A command that rebuilds the service.                                         |
| `stale_src`  | A source directory. The console shows "périmé" when a file is newer.         |
| `ready_tcp`  | A `host:port`. The start sequence waits until the port answers.              |
| `env`        | A `[service.env]` table of variables for the process.                        |
| `depends_on` | Documentation only. The daemon does not apply it.                            |
| `note`       | A remark that the console shows on the card.                                 |
| `ui`         | The URL of the web page of the service, on the loopback interface only.      |

A `[[config_file]]` block declares a text file that the `Config` tab edits.

| Field     | Function                                                                       |
| --------- | ------------------------------------------------------------------------------ |
| `name`    | The identity of the file in the console. It must be unique.                    |
| `path`    | The file, relative to the root of the repository. It must stay in it.          |
| `service` | The service that reads the file.                                               |
| `hot_reload` | `true` when the service follows the file. The console then offers no restart. |
| `note`    | A remark that the console shows under the title.                               |

A `[profile.<name>]` block gives a named subset of services. The console starts a profile in the
order of the file.

`io_chat` and `terminal` are not in the manifest: `io_chat` has no source code, and `terminal` is the
daemon itself. `io_visage` is in the manifest, with a `cwd` in the sibling repository `../2D_Aletheia`.

## 🔍 What the console shows

- **Host**: CPU, RAM, GPU, VRAM and temperature, each 2 s (`psutil` and `nvidia-smi`).
- **Each service**: state, uptime, PID, and the CPU, the RAM and the VRAM of its process tree. The
  daemon sums the tree, because a service can start its own children.
- **The bus**: the daemon reads the monitoring endpoint of NATS (`/varz` and `/connz`) on port 8222.
  It gives the message rate and the list of the connected clients. **The daemon does not subscribe
  to the bus.** No payload goes through it: no audio frame, and no conversation content. Each
  service gives a name to its NATS connection, thus `/connz` shows which service is connected.
- **The logs**: a buffer of 2000 lines for each service, in memory. The buffer stays across a
  restart of the service. It disappears with the daemon. Nothing goes to the disk.

The log panel follows the last line. Scroll up to stop it, and use the button to follow again. It
filters the lines by level and by text, and it copies the lines that it shows.

The log panel has a resize handle on its left edge. Drag it, or give it the focus and use the left
and right arrow keys. A double click puts it back to 460 px. The browser keeps the width in
`localStorage`, thus it stays across a reload. The width has a floor of 320 px and a ceiling that
leaves 620 px to the main column. Below a window of 940 px, the panel covers the page.

## 🎨 The interface

The console uses the brand of Aletheia (`brand/GUIDELINES.md`): the logo, the four colors, Jost for
the headings and Inter for the text. The fonts are in `web/fonts/`, thus the console operates with
no network access.

- **Themes**: light, dark, or the theme of the system, which is the default. `style.css` gives the
  colors in two blocks of roles, one for each theme. Add a color there, never in a rule.
- **The scene at the top of `Services`** shows Aletheia and the state of the system in two words:
  `dort`, `s'éveille`, `veille`, `écoute`, `réfléchit`, `parle`, `somnole`, `s'endort` or
  `vacille`. The services of the selected profile are around her, clockwise in the start order. A
  service that is not in the profile appears too when it runs or when it is in error. Each one has
  a nerve that goes to its organ. A light on a nerve is a real log line of the service. The nerve of
  `nats` beats at the message rate of the bus. A click on a service opens its logs.
- **One action** is under her, and it changes with the state: wake her up, follow the start, write to
  her, or start again the service that crashed. Her answer appears as a subtitle.
- **The silks**: each service wears a pattern and two colors, as a jockey does. The rim gives the
  state. The same silk identifies the service in the list, the logs, the VRAM bar and the tickets.
  `organs.js` holds the silk, the role and the organ of each service. A new service gets a silk from
  its name.
- **The portrait**: `portrait.py` builds `web/aletheia/` from `../2D_Aletheia` at the start of the
  daemon. There is one canvas only: it goes from the scene to the header, to `Chat` and to `Avatar`.
  It draws 24 to 60 images each second, and none when the page is hidden. With "reduce motion", she
  takes her pose and stays still.
- **Keyboard**: `Ctrl+K` opens the command palette (tabs, services, profiles, themes), `/` goes to
  the filter, and `Esc` closes the panel. The tab is in the address, thus a reload stays on it.
- **Confirmation**: a command that stops many services, or that deletes a ticket, needs a second
  click on the same button.
- **Drafts**: a change of tab or of file keeps a text that you did not save. The browser asks
  before it closes the page. A reload loses the draft.

There is no build step. `app.js` holds the stream and the top bar, and each tab has its own module.
`scene.js` holds the scene and the state of Aletheia, `her.js` the portrait, and `ui.js` the shared
parts.

## 💬 The Chat tab

The tab does the work of `io_text` from the browser: it publishes on `io.user.msg.text` and it
shows the answer. `Enter` sends. `Shift+Enter` gives a new line.

The answer appears word by word: the daemon rebuilds it from `lobe.fragment_stream`, and it sends
the message again at each fragment. A cursor shows that the last fragment is not there yet. A turn
with no text is a `stay_silent` call, and the tab writes "Elle a choisi de se taire". The lips of the
portrait follow the text. The sound stays the work of `io_voix`. The field under Aletheia in the
`Services` tab sends the same message, and the two fields share one draft.

**This is the only place where the daemon touches the bus.** It publishes one topic, it subscribes
to one topic, and `/connz` shows the daemon under the name `terminal` with one subscription. That
number is the check. ADR 0004 explains why an audio topic must never join that list.

The messages stay in memory, in a buffer of 200. The buffer disappears with the daemon, like the
log buffers, and nothing goes to the disk.

`io_text` stays in the manifest. It works when the console does not run.

## 👤 The Avatar tab

The tab is her dressing room. The emotions, the gestures, the framing and the text to articulate act
on the portrait of the console, with no service. Nothing of it goes to the stream.

The `À l'antenne` block is about the real renderer: the page of `io_visage`, served by the avatar
server of the sibling repository `../2D_Aletheia`.

- `Démarrer`, `Arrêter` and `Redémarrer` act on the service `io_visage`.
- The text gives the state of the NATS bridge of the avatar server and the number of renderers.
- `Voir la page du stream` shows the page of `io_visage` in a frame, with its own control panel. The
  frame is a renderer, as the OBS browser source is. With the frame open and OBS connected, the
  count is 2.
- `Ouvrir à part` opens the page in a new browser tab. `Copier l'URL OBS` copies the URL of the
  browser source.

The console mounts the frame only while you look at it. The daemon reads `/api/health` of the
avatar server at each sample, because the browser cannot read it from another origin. The `ui`
field of `io_visage` in `services.toml` gives the URL.

A remote access through an SSH tunnel needs the port 7430 in addition to the port 7420, because the
browser loads the frame directly from the avatar server.

## 🗂️ The Kanban tab

The tab shows two boards.

- **`Tickets`** shows the files of the `tickets/` folder at the root of the repository, in five
  columns, one for each status. Drag a card to change its status: the daemon writes the new
  `status` and `updated` lines to the file. The console also creates, edits and deletes a ticket.
  `tickets.py` reads the folder again each time a date changes. It holds no lock and no cache,
  because the developer and the agents write the same files. `docs/agents/tickets.md` is the
  contract of the files.
- **`Issues`** shows the GitHub issues of the repository, read through the `gh` CLI, in one column
  for each triage state (`docs/agents/triage-labels.md`). The board writes nothing: it does not
  close an issue, it does not apply a label, and it does not copy an issue into `tickets/`. The
  daemon keeps the answer of `gh` for 300 s. The refresh button asks `gh` again. When `gh` fails,
  the board shows the reason.

`gh` must be installed and authenticated for the `Issues` board. The other tabs do not need it.

## ✏️ The Config tab

The tab edits the three Markdown files of the prompt of `lobe_frontal`: `PERSONA.md` (the
character), `MEMORY.md` (the permanent knowledge) and `USER.md` (who speaks to her). `Ctrl+S`
writes the file.

`PromptBuilder` compares the date of each file before each prompt. **An edit applies at the next
prompt, with no restart.** The three blocks carry `hot_reload = true`, thus the console says
"appliqué au prochain prompt" and offers no restart button.

`SOUNDBOARD.toml` declares the sounds of the `play_sound` tool. `io_voix` reads it again in 5 s
maximum. Above the text, the tab shows one switch for the whole soundboard and one for each sound
(`web/soundboard.js`). A click changes the `enabled` key and writes the file. If the text has a
change that is not saved, the click changes the text only, and you save the two together.

A `[[config_file]]` block without `hot_reload` gets the other message and a `Restart <service>`
button, because the daemon is also the supervisor. `false` is the default: a restart is the answer
that is always correct.

Three guards protect the files:

- The daemon writes no path that a `[[config_file]]` block does not name. The API takes a `name`.
  It never takes a path from the browser.
- The browser sends the version of the file that it read. The daemon refuses to write over a newer
  version, and it gives the version on disk back. Thus an edit that you make in an editor at the
  same time does not disappear in silence. The console then offers the two files, and you choose.
- The daemon copies the file to `<name>.bak` before each write, and it writes through a temporary
  file. Thus a daemon that dies in the middle of a write leaves the old file whole.

`*.bak` is in `.gitignore`.

## 🖥️ The services that are terminal applications

The daemon gives a pseudo-terminal to each child, because two services need one:

- `lobe_frontal` runs a Textual TUI. Its output is a sequence of screen repaints, not log lines.
  The manifest gives `log_file = "lobe_frontal.log"`, thus the console reads the file that ADR 0001
  already writes. The daemon still reads the pseudo-terminal and discards it, or the service blocks
  when the terminal buffer becomes full.
- `io_text` is an interactive editor. Start it in your own terminal. The console shows its state
  only.

## 🔀 The pairs that share a device

Some entries come in groups. Two members of a group must never run together. The key `takes` of
`services.toml` gives the device that an entry takes for itself, and the daemon applies the rule:

- It refuses to start a service while another one holds its device.
- It refuses a manifest where a profile starts two services that take the same device.
- It stops a holder only when the request names it: `POST /api/services/io_voix_muet/start?replace=io_voix`.

The console shows the exchange before it does it. The button of the second service is `Échanger`,
and the button of a profile is `Passer à discord`. The first click names the services that stop. The
second click does the exchange. A service with the same role in `web/organs.js`, for example another
model on port 8080, is a stand-in: it takes the place in the profile, and nothing stops it.

The groups are:

- `io_oreilles` / `io_oreilles_discord`: the local microphone, or the per-speaker audio of a
  Discord voice channel (`--discord`).
- `io_voix` / `io_voix_muet`: the local speaker, or `MUTE_LOCAL_PLAYBACK=1`, which publishes the
  audio on NATS only. Use the muted one with `io_discord`, because the bot plays the audio itself.
- `llama-server` / `llama-server-qwen` / `llama-server-bonsai` / `llama-server-luth` /
  `llama-server-aletheia` / `llama-server-aletheia-qwen` / `llama-server-aletheia-qwen-dpo`: seven
  LLM models on the same port,
  `127.0.0.1:8080`, and on the same GPU.
  `llama-server` (Gemma) is the one in the profiles. Start another one by hand in its place.
  `llama-server-aletheia` is LFM3 1.7B with the Aletheia LoRA, and `llama-server-aletheia-qwen`
  is Qwen3.5 4B with the Aletheia LoRA, trained with QAT for its Q4_K_M file;
  `llama-server-aletheia-qwen-dpo` is the same model after DPO and 200 RL steps (candidate), with speculative
  decoding by its MTP head, retrained on the outputs of the model (about 1.7× faster generation): set
  `TEMPERATURE=0.1` in `services/lobe_frontal/.env` before you start `lobe_frontal` with either.
- `io_yeux` / `io_yeux_lfm`: the same screen capture. `io_yeux_lfm` sends the screen to
  `llama-server-lfm3-vl` on port 8081. Start `llama-server-luth`, `llama-server-aletheia` or
  `llama-server-aletheia-qwen` with `llama-server-lfm3-vl`: they use different ports.

Both `io_voix` entries carry `A8_VOICE_WAV` and `A8_VOICE_TEXT` in their `[service.env]`. Without a
reference voice, Audio8 invents a new voice for each fragment. The recording lives in
`services/io_voix/voices/`, and `A8_VOICE_TEXT` must be its exact transcript.

## 🦀 The Rust services

The manifest points at `target/release/<binary>`, not at `cargo run`. Thus the start is immediate,
the uptime is correct, and there is no `cargo` process in the tree. `cargo run --release` on
`io_oreilles` can compile 579 MB of CUDA code in silence before it starts.

Use the `Rebuild` button after a change of the source. The console shows a "périmé" badge when a
source file is newer than the binary.

## 🧪 Tests

```bash
cd services/terminal
../../venv/bin/python -m pytest tests/
node --test tests/soundboard.test.mjs   # the switches of the soundboard
```

## 🔮 Not in V0.1

The message rate, the end-to-end latency and the p95 stay
the property of `services/benchmark`, which measures them correctly. A browser shell, the launch of
`io_chat`, and the persistence of the logs are not present. The chat tab sends text
only: `io.user.msg.text` accepts an `images` field, and the tab does not fill it.
