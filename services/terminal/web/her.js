// Aletheia herself. The animation engine of ../2D_Aletheia draws her in one
// WebGL canvas, and the console has only one: it moves from the scene to the
// header or to the chat, thus she is one person and not a copy in each tab.
//
// The files come from portrait.py (web/aletheia/, not in git). Without them, or
// without WebGL 2, a still picture takes her place and all the rest operates.
import { html, useState, useEffect, useLayoutEffect, useRef } from "/web/vendor/htm-preact.module.js";

const BASE = "/web/aletheia/";
const STILL = "/web/brand/aletheia.webp";
const EYES = { x: 856, y: 305 };  // between the lenses, in units of the model
const calm = window.matchMedia("(prefers-reduced-motion: reduce)");

// What she shows for each state of the system. `params` stay until the next
// state; `emotion` comes from expressions.json of the engine. `fps` is a budget:
// the GPU belongs to the models, and a sleeper does not need sixty images.
const FEELINGS = {
  asleep: {
    emotion: ["sleepy", 0.7], fps: 24, still: true,
    params: { EyeOpen_L: 0, EyeOpen_R: 0, HeadAngleY: -11, HeadAngleZ: 6, EarAngle_L: -0.5, EarAngle_R: -0.6, MouthForm: 0.25 },
  },
  dozing: {
    emotion: ["sleepy", 0.6], fps: 24, still: true,
    params: { EyeOpen_L: 0.42, EyeOpen_R: 0.36, HeadAngleY: -6, HeadAngleZ: 4 },
  },
  waking: {
    emotion: ["sleepy", 0.35], fps: 40,
    params: { EyeOpen_L: 0.6, EyeOpen_R: 0.55, HeadAngleY: -3, HeadAngleZ: 3 },
  },
  awake: { emotion: ["content", 0.9], fps: 40 },
  listening: { emotion: ["content", 0.4], fps: 40, listen: true },
  thinking: { emotion: ["thinking", 0.8], fps: 40 },
  speaking: { emotion: ["content", 0.7], fps: 60 },
  unwell: { emotion: ["dismay", 1], fps: 40 },
};

let avatar = null;
let failed = false;
let loading = null;
let feeling = "asleep";
let forced = null;      // an emotion that the Avatar tab holds
let raf = 0;
let last = 0;
let busyUntil = 0;      // full frame rate until this time
let camera = null;
const queue = [];       // the text that her mouth still has to say
const hosts = [];       // the places that want her, see <Portrait>
const watchers = new Set();
const canvas = document.createElement("canvas");
canvas.setAttribute("aria-hidden", "true");

/** The still picture takes her place, and the rest of the console goes on. */
function giveUp(reason) {
  console.info(`Portrait fixe : ${reason}`);
  avatar = null;
  failed = true;
  canvas.remove();
  tell();
}
// The models can take all the memory of the GPU, and the browser then loses its
// context.
canvas.addEventListener("webglcontextlost", () => giveUp("contexte WebGL perdu"));

const tell = () => watchers.forEach((f) => f());
const hurry = (ms = 900) => { busyUntil = Math.max(busyUntil, performance.now() + ms); run(); };

// ---------- the engine ----------

function load() {
  loading ??= (async () => {
    try {
      const { Avatar } = await import(`${BASE}engine/src/avatar.js`);
      avatar = await Avatar.load({ base: BASE, canvas, model: "live", seed: 7 });
      avatar.renderer.maxPixels = 3e6;
      if (calm.matches) avatar.idleOn = false;
      feel(feeling, true);
      avatar.advance(calm.matches ? 2 : 0.6);  // she is in her pose at the first image
      settle();
    } catch (error) {
      giveUp(error.message);
    }
    tell();
  })();
  return loading;
}

function run() {
  if (!raf && avatar && canvas.isConnected) { last = 0; raf = requestAnimationFrame(frame); }
}

function frame(now) {
  raf = 0;
  if (!avatar || !canvas.isConnected) return;
  const host = hosts.find((h) => h.el === canvas.parentNode);
  const busy = now < busyUntil || avatar.lipsync.speaking;
  // With "reduce motion", she takes her new pose and then stays still.
  if (calm.matches && !busy && last) return;
  raf = requestAnimationFrame(frame);
  const dt = last ? (now - last) / 1000 : 1 / 60;
  const cap = busy ? 60 : Math.min(FEELINGS[feeling].fps, host?.fps || 60);
  if (dt < 1 / cap - 0.004) return;
  last = now;
  if (dt > 0.5) avatar.rig.reset();
  try {
    speakNext();
    avatar.update(dt);
    aim(host, dt);
    avatar.render();
  } catch (error) {
    giveUp(error.message);  // the engine moves on its own side, in ../2D_Aletheia
  }
}

/** Move the camera of the engine towards the frame that the place asks for. */
function aim(host, dt) {
  const want = host?.camera;
  if (!want) return;
  const k = camera ? 1 - Math.exp(-dt / 0.22) : 1;
  camera ??= { ...want };
  for (const key of ["x", "y", "h"]) camera[key] += (want[key] - camera[key]) * k;
  if (Math.abs(want.h - camera.h) > 2) hurry(120);
  const w = camera.h * (canvas.clientWidth / Math.max(1, canvas.clientHeight));
  avatar.renderer.view = [camera.x - w / 2, camera.y - camera.h / 2, w, camera.h];
}

// ---------- what the rest of the console asks ----------

/** Give her the state of the system. */
export function feel(name, again = false) {
  if (name === feeling && !again) return;
  const before = feeling;
  feeling = name;
  if (!avatar) return;
  const f = FEELINGS[name];
  const slow = before === "asleep" || name === "asleep" ? 1.1 : 0.5;
  avatar.release(null, slow);
  if (f.params) avatar.set(f.params, slow);
  for (const [id, target] of Object.entries(avatar.target)) if (f.params && id in f.params) target.done = false;
  const [emotion, intensity] = forced || f.emotion;
  avatar.command({ type: "emotion", name: emotion, intensity });
  avatar.command({ type: "listen", on: Boolean(f.listen) });
  avatar.command({ type: "idle", blink: !f.still, gaze: !f.still });
  if (f.still) avatar.command({ type: "look", x: 0, y: 0, duration: 1 });
  if (!again) {
    if (name === "awake" && ["asleep", "dozing", "waking"].includes(before)) {
      gesture("attention");
      setTimeout(() => gesture("bounce", 0.7), 500);
    }
    if (name === "unwell") gesture("earsDown");
  }
  hurry(1600);
}

export function gesture(name, intensity = 1) {
  if (!avatar || (calm.matches && !forced)) return;
  avatar.command({ type: "gesture", name, intensity });
  hurry(2400);
}

/** The Avatar tab holds an emotion. `null` gives her mood back to the system. */
export function holdEmotion(name, intensity = 1) {
  forced = name ? [name, intensity] : null;
  feel(feeling, true);
}

/** She says a text: the mouth only, the voice is the work of io_voix. */
export function say(text) {
  if (!avatar || !text.trim()) return;
  queue.push(text);
  hurry();
  speakNext();
}
export const hush = () => { queue.length = 0; if (avatar) avatar.command({ type: "speak", phase: "stop" }); };

function speakNext() {
  const speaking = avatar.lipsync.speaking;
  if (!speaking && queue.length) avatar.command({ type: "say", text: queue.splice(0).join(" ") });
  if (speaking !== speakNext.was) { speakNext.was = speaking; tell(); }
}

/** True while her mouth moves. */
export function useSpeaking() {
  const [value, setValue] = useState(false);
  useEffect(() => {
    const read = () => setValue(Boolean(avatar && (avatar.lipsync.speaking || queue.length)));
    watchers.add(read);
    return () => watchers.delete(read);
  }, []);
  return value;
}

// ---------- the eyes follow the pointer ----------

let restTimer = 0;
export function lookAt(clientX, clientY, head = 0.5) {
  if (!avatar || !canvas.isConnected || !camera || FEELINGS[feeling].still || forced) return;
  const box = canvas.getBoundingClientRect();
  const scale = box.height / camera.h;
  const x = clientX - (box.left + box.width / 2 + (EYES.x - camera.x) * scale);
  const y = clientY - (box.top + box.height / 2 + (EYES.y - camera.y) * scale);
  avatar.command({ type: "look", head, duration: 0.45, x: (1.5 * x) / window.innerWidth, y: (-1.7 * y) / window.innerHeight });
  clearTimeout(restTimer);
  restTimer = setTimeout(() => avatar.command({ type: "look", x: 0, y: 0, duration: 0.9 }), 3500);
}
window.addEventListener("pointermove", (e) => { if (!calm.matches && e.pointerType !== "touch") lookAt(e.clientX, e.clientY); }, { passive: true });

/** A touch on her head. Asleep, only an ear moves. */
function pet() {
  if (!avatar) return;
  if (FEELINGS[feeling].still) { gesture(Math.random() < 0.5 ? "earFlick" : "earFlickR"); return; }
  avatar.command({ type: "emotion", name: "love", intensity: 0.9, duration: 1.8 });
  gesture(["wink", "tilt", "earFlick"][Math.floor(Math.random() * 3)]);
}

// ---------- the places ----------

// The most important visible place gets the canvas.
function settle() {
  const best = hosts.filter((h) => h.visible).sort((a, b) => b.rank - a.rank)[0];
  for (const h of hosts) h.el.toggleAttribute("data-live", h === best);
  if (!avatar || !best || canvas.parentNode === best.el) return;
  best.el.appendChild(canvas);
  camera = null;
  aim(best, 0);
  avatar.render();
  hurry(300);
}

/**
 * A place for Aletheia. `camera` is { x, y, h }: the point of the model at the
 * centre of the place, and the height of the model that it shows. `rank` decides
 * between two visible places.
 */
export function Portrait({ camera: frameOf, rank = 1, visible = true, fps, touch = false }) {
  const el = useRef(null);
  const host = useRef(null);
  const [still, setStill] = useState(failed);
  const [ready, setReady] = useState(Boolean(avatar));

  useLayoutEffect(() => {
    host.current = { el: el.current, rank, visible, fps, camera: frameOf };
    hosts.push(host.current);
    settle();
    load();
    const follow = () => { setStill(failed); setReady(Boolean(avatar)); };
    watchers.add(follow);
    return () => {
      watchers.delete(follow);
      hosts.splice(hosts.indexOf(host.current), 1);
      if (canvas.parentNode === el.current) canvas.remove();
      settle();
    };
  }, []);
  useLayoutEffect(() => {
    Object.assign(host.current, { rank, visible, fps, camera: frameOf });
    settle();
    hurry(400);
  }, [rank, visible, fps, frameOf.x, frameOf.y, frameOf.h]);

  return html`
    <div class=${`her ${ready ? "ready" : ""} ${still ? "still" : ""}`} ref=${el} role="img" aria-label="Aletheia"
         onClick=${touch ? pet : undefined}>
      ${still && html`<img src=${STILL} alt="" />`}
    </div>`;
}

export const vocabulary = async () => {
  await load();
  return avatar ? avatar.schema() : null;
};
