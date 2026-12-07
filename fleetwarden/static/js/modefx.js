// The animation when switching between Server and Fleet mode. Each person picks one (Appearance, in the menu under
// their name); kept in this browser. "Zoom out to fleet" is the default: the server shrinks into its own tile on the
// Board, and on the way back its tile grows into the page - the switch shows what it means (one server <-> many).
//
// How it works: when the switch is pressed, a picture (a copy) of the page now shown is laid over the content area;
// the other mode's page is built underneath; then the picture and the new page are animated together, and the
// picture is removed. People who ask their system for less motion get no animation.
import { h, remembered, remember } from './ui.js';

export const EFFECTS = [
  ['zoom', 'Zoom out to fleet', 'The server shrinks into its tile among all servers; back again, its tile grows into the page.'],
  ['flip', 'Page flip', 'The page turns over like a book.'],
  ['ripple', 'Ripple from the switch', 'The new mode spreads in a circle from the switch you pressed.'],
  ['cube', 'Cube turn', 'The view turns like the side of a cube.'],
  ['stack', 'Card stack', 'The page steps back and the other one slides over it.'],
  ['fade', 'Soft fade', 'A quiet blur and fade.'],
  ['none', 'None', 'Switch at once, without animation.'],
];
const KEY = 'fleetwarden.switchEffect';
export const getEffect = () => { const v = remembered(KEY, 'zoom'); return EFFECTS.some(([k]) => k === v) ? v : 'zoom'; };
export const setEffect = (v) => remember(KEY, v);
const reduced = () => matchMedia('(prefers-reduced-motion: reduce)').matches;
const MS = 560;
const EASE = 'cubic-bezier(.3,.7,.2,1)';

// Called when the switch is pressed, before the other mode's page is opened. -> what finish() needs, or null.
export function begin(main, toMode, fromHash, switchEl) {
  const effect = getEffect();
  const old = main.firstElementChild;
  if (effect === 'none' || reduced() || !old) return null;
  const box = main.getBoundingClientRect();
  const layer = h('div', { class: 'modefx', 'aria-hidden': 'true' });
  Object.assign(layer.style, { left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`, height: `${box.height}px` });
  const face = h('div', { class: 'modefx-face' });
  const copy = old.cloneNode(true);
  copy.style.transform = `translateY(${-main.scrollTop}px)`;
  face.append(copy);
  layer.append(face);
  document.body.append(layer);
  const safety = setTimeout(() => layer.remove(), 4000);         // never left behind, whatever happens
  const sw = switchEl && switchEl.getBoundingClientRect();
  return { effect, toMode, fromHash, layer, face, box, safety, origin: sw ? { x: sw.left + sw.width / 2, y: sw.bottom } : null };
}

const serverOf = (hash) => { const m = (hash || '').match(/^#\/servers\/([^/]+)/); return m ? decodeURIComponent(m[1]) : null; };
const tileIn = (root, name) => (name ? [...root.querySelectorAll('.tile[data-name]')].find((t) => t.dataset.name === name) : null);

// Called once the other mode's page is in place.
export async function finish(tx, main) {
  const page = main.firstElementChild;
  const { effect, layer, face, box } = tx;
  const toFleet = tx.toMode === 'fleet';
  const dir = toFleet ? 1 : -1;
  const keep = { overflow: main.style.overflow, position: main.style.position, zIndex: main.style.zIndex };
  const above = () => { main.style.position = 'relative'; main.style.zIndex = '41'; main.style.overflow = 'hidden'; };   // new page over the picture
  const anims = [];
  const go = (el, frames, opts = {}) => { if (el) anims.push(el.animate(frames, { duration: MS, easing: EASE, fill: 'both', ...opts })); };
  try {
    if (effect === 'zoom') {
      if (toFleet) {
        const tile = tileIn(page, serverOf(tx.fromHash));
        if (tile) {                                                  // into its own tile on the Board
          const t = tile.getBoundingClientRect();
          face.style.transformOrigin = '0 0';
          go(face, [{ transform: 'none', borderRadius: '0px', opacity: 1 },
            { transform: `translate(${t.left - box.left}px, ${t.top - box.top}px) scale(${t.width / box.width}, ${t.height / box.height})`, borderRadius: '40px', opacity: 1, offset: 0.85 },
            { transform: `translate(${t.left - box.left}px, ${t.top - box.top}px) scale(${t.width / box.width}, ${t.height / box.height})`, borderRadius: '40px', opacity: 0 }]);
          [...page.querySelectorAll('.tile')].filter((x) => x !== tile).forEach((x, i) => go(x, [{ opacity: 0, transform: 'scale(.9)' }, { opacity: 1, transform: 'none' }],
            { duration: 320, delay: 200 + Math.min(i, 12) * 35 }));
          go(tile, [{ boxShadow: '0 0 0 0 transparent' }, { boxShadow: '0 0 0 4px color-mix(in srgb, var(--fleet-glow) 45%, transparent)', offset: 0.6 }, { boxShadow: '0 0 0 0 transparent' }],
            { duration: 900, delay: MS - 120 });
        } else {                                                     // any other fleet page: zoom out generally
          face.style.transformOrigin = '50% 40%';
          go(face, [{ transform: 'none', opacity: 1 }, { transform: 'scale(.4)', opacity: 0 }]);
          go(page, [{ transform: 'scale(1.06)', opacity: 0 }, { transform: 'none', opacity: 1 }]);
        }
      } else {
        const tile = tileIn(face, serverOf(location.hash));
        if (tile) {                                                  // its tile grows into the server's page
          const t = tile.getBoundingClientRect();
          above();
          page.style.transformOrigin = '0 0';
          go(page, [{ transform: `translate(${t.left - box.left}px, ${t.top - box.top}px) scale(${t.width / box.width}, ${t.height / box.height})`, borderRadius: '40px', opacity: 0.3 },
            { transform: 'none', borderRadius: '0px', opacity: 1 }]);
          go(face, [{ opacity: 1 }, { opacity: 0 }], { duration: MS * 0.8 });
        } else {
          face.style.transformOrigin = '50% 40%';
          go(face, [{ transform: 'none', opacity: 1 }, { transform: 'scale(1.12)', opacity: 0 }]);
          go(page, [{ transform: 'scale(.9)', opacity: 0 }, { transform: 'none', opacity: 1 }]);
        }
      }
    } else if (effect === 'flip') {
      face.style.transformOrigin = toFleet ? 'left center' : 'right center';
      const shade = h('div', { class: 'modefx-shade', style: `background:linear-gradient(${toFleet ? 90 : 270}deg, transparent, rgba(0,0,0,.08) 55%, rgba(0,0,0,.32))` });
      face.append(shade);
      go(face, [{ transform: 'perspective(2200px) rotateY(0)' }, { transform: `perspective(2200px) rotateY(${-6 * dir}deg)`, offset: 0.12 },
        { transform: `perspective(2200px) rotateY(${-104 * dir}deg)` }], { duration: 660, easing: 'cubic-bezier(.45,.05,.3,1)' });
      go(shade, [{ opacity: 0 }, { opacity: 1 }], { duration: 660, easing: 'ease-in' });
      go(page, [{ filter: 'brightness(.82)', transform: 'scale(.988)' }, { filter: 'none', transform: 'none' }], { duration: 660, easing: 'ease-out' });
    } else if (effect === 'ripple') {
      above();
      const m = main.getBoundingClientRect();
      const o = tx.origin || { x: m.left + m.width / 2, y: m.top };
      const x = o.x - m.left; const y = o.y - m.top;
      const r = Math.hypot(Math.max(x, m.width - x), Math.max(y, m.height - y)) + 20;
      go(main, [{ clipPath: `circle(0px at ${x}px ${y}px)` }, { clipPath: `circle(${r}px at ${x}px ${y}px)` }], { duration: 620 });
    } else if (effect === 'cube') {
      face.style.transformOrigin = toFleet ? 'left center' : 'right center';
      page.style.transformOrigin = toFleet ? 'right center' : 'left center';
      go(face, [{ transform: 'perspective(1600px) rotateY(0)', filter: 'brightness(1)' }, { transform: `perspective(1600px) rotateY(${-90 * dir}deg)`, filter: 'brightness(.7)' }]);
      go(page, [{ transform: `perspective(1600px) rotateY(${90 * dir}deg)`, filter: 'brightness(.7)' }, { transform: 'perspective(1600px) rotateY(0)', filter: 'brightness(1)' }]);
    } else if (effect === 'stack') {
      above();
      go(face, [{ transform: 'none', opacity: 1 }, { transform: `translateX(${-6 * dir}%) scale(.92)`, opacity: 0.35 }]);
      go(page, [{ transform: `translateX(${100 * dir}%)` }, { transform: 'none' }]);
    } else if (effect === 'fade') {
      go(face, [{ opacity: 1, filter: 'blur(0px)' }, { opacity: 0, filter: 'blur(6px)' }], { duration: 420 });
      go(page, [{ filter: 'blur(4px)' }, { filter: 'blur(0px)' }], { duration: 420 });
    }
    // done when every animation has finished - or after a plain timer, whichever comes first: a page in a background
    // tab does not run its animations, and the picture must never stay behind
    await Promise.race([Promise.all(anims.map((a) => a.finished.catch(() => {}))), new Promise((r) => setTimeout(r, 1800))]);
  } finally {
    anims.forEach((a) => a.cancel());
    Object.assign(main.style, keep);
    if (page) page.style.transformOrigin = '';
    clearTimeout(tx.safety);
    layer.remove();
  }
}

// Stops a picture that is still waiting (the page did not open, or the person clicked elsewhere).
export function abandon(tx) { if (tx) { clearTimeout(tx.safety); tx.layer.remove(); } }
