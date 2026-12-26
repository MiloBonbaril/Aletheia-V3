// Her place outside the scene: the disc and Aletheia, in the Chat and the Avatar tabs.
import { html, useState, useLayoutEffect, useRef } from "/web/vendor/htm-preact.module.js";
import { Portrait } from "/web/her.js";

// view: the top of the frame and the part of her that it shows, in units of the
// model (1728 x 2304), then the radius of the disc and its centre in the frame.
const VIEWS = {
  face: { top: -10, height: 560, width: 470, disc: [0.56, 0.52] },
  bust: { top: -40, height: 960, width: 760, disc: [0.43, 0.46] },
  talk: { top: -70, height: 900, width: 600, disc: [0.4, 0.45] },
  full: { top: -60, height: 2420, width: 1180, disc: [0.36, 0.42] },
};

export function Loge({ view = "bust", rank = 2, children }) {
  const el = useRef(null);
  const [size, setSize] = useState(null);
  useLayoutEffect(() => {
    const read = () => setSize([el.current.clientWidth, el.current.clientHeight]);
    read();
    const observer = new ResizeObserver(read);
    observer.observe(el.current);
    return () => observer.disconnect();
  }, []);
  const { top, height, width, disc } = VIEWS[view];
  const [w, h] = size || [1, 1];
  // A narrow frame shows more height, thus her shoulders stay in it.
  const shown = Math.max(height, width * (h / w));
  const r = Math.min(h * disc[0], w * (view === "talk" ? 0.43 : 0.6));
  return html`
    <div class="loge" ref=${el} style=${{ "--cx": `${w / 2}px`, "--cy": `${h * disc[1]}px`, "--r": `${r}px` }}>
      ${size && html`
        <div class="disc"></div>
        <${Portrait} camera=${{ x: 856, y: top + shown / 2, h: shown }} rank=${rank} touch />`}
      ${children}
    </div>`;
}
