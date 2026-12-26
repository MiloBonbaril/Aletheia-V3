# The terminal shows the avatar in a frame, and the engine stays in 2D_Aletheia

The daemon of `services/terminal` already starts and stops `io_visage` (ADR 0007). The console did
not show the avatar: you opened `http://127.0.0.1:7430/` in another browser tab. The `Avatar` tab of
the console now shows the page of the engine in an `<iframe>`.

**The console connects to the engine. It does not include it.** The avatar server of
`2D_Aletheia` serves the page, the parts, the manifest and the `/ws` relay. The console puts that
page in a frame, and it adds the controls of the supervisor around it: start, stop, restart, the
state of the NATS bridge, the number of renderers, and the URL of the OBS browser source.

**The frame is a renderer.** The page of the engine connects to `/ws` as a renderer, as the OBS
browser source does. It animates the avatar and it answers the commands. The console mounts the
frame only while the `Avatar` tab is open, thus a closed tab costs no CPU.

**The daemon reads `/api/health` of the avatar server.** The console cannot read it: the console
(`127.0.0.1:7420`) and the avatar server (`127.0.0.1:7430`) have different origins, and the avatar
server sends no CORS header. The daemon reads it at each sample (2 s, timeout 1 s) while `io_visage`
runs, and it gives `avatar` in the state snapshot. This is HTTP on the loopback interface. It is not
a NATS subscription, thus ADR 0004 does not change.

**The manifest gives the URL.** A `[[service]]` block can carry `ui`, the URL of the web page of the
service. The manifest refuses a `ui` that is not `http://127.0.0.1:` or `http://localhost:`: the
console runs arbitrary commands, and a page from the network must never get a frame in it.

**Considered options:**

- The daemon serves the files of the engine itself (`/avatar/engine/…`). Rejected: the relay `/ws`
  and the NATS bridge stay in the avatar server, thus the daemon must also relay the WebSocket. The
  protocol then lives in two repositories, which ADR 0007 refuses.
- A link that opens the preview in a new browser tab. Rejected as the only answer: the console is
  the single place where you work on Aletheia. The tab keeps the link (`Ouvrir à part`).
- A new page for the console, with its own controls, that loads the engine as a module. Rejected:
  the preview page of the engine already has the complete control panel, and it changes with the
  engine.

**Consequences:** a remote access through an SSH tunnel needs the port 7430 in addition to the
port 7420 (`ssh -L 7420:127.0.0.1:7420 -L 7430:127.0.0.1:7430 …`), because the browser loads the
frame directly from the avatar server. The renderer count includes the frame of the console: with
the tab open and OBS connected, the count is 2.
