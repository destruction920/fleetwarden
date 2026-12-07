// What is waiting to be applied: per server, the parameters saved in the configuration file but not in effect on the
// running database yet (the value in effect, the saved value, reload or restart, who saved it). Shown from Home and
// from the Fleet board; from the board, the servers can be selected at once to reload or restart them together.
import { dialog, h, relTime } from './ui.js';
import { empty } from './layout.js';

export function showPending(servers, { onSelect } = {}) {
  const list = servers.filter((s) => s.pending);
  const restart = list.filter((s) => s.pending.pending === 'restart').length;
  const close = () => document.querySelector('.overlay')?.remove();
  const row = (s) => {
    const p = s.pending; const params = Object.entries(p.params || {});
    return h('section', { class: 'pend-srv' },
      h('div', { class: 'pend-head' }, h('a', { class: 'link', href: `#/servers/${encodeURIComponent(s.name)}/parameters`, text: s.name, onclick: close }),
        h('span', { class: 'muted', text: `${s.engine.name} ${s.version || ''}` }),
        h('span', { class: `chip ${p.pending === 'restart' ? 'warn' : ''}`, text: p.pending === 'restart' ? 'Needs a restart' : 'Needs a reload' }),
        h('span', { class: 'muted', style: 'margin-left:auto', text: p.set_at ? `saved ${relTime(p.set_at)}` : '' })),
      h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, ['Parameter', 'In effect', 'Saved', 'Takes effect after', 'By'].map((t) => h('th', { text: t })))),
        h('tbody', {}, params.map(([n, v]) => h('tr', {}, h('td', { class: 'mono', text: n }), h('td', { class: 'mono muted', text: v.old ?? '?' }),
          h('td', { class: 'mono', text: v.new ?? '?' }), h('td', { text: v.needs === 'restart' ? 'a restart' : 'a reload' }), h('td', { class: 'muted', text: v.by || '' })))))),
      h('div', { style: 'margin-top:8px' }, h('a', { class: 'btn', href: `#/servers/${encodeURIComponent(s.name)}/parameters`, onclick: close }, 'Open Server parameters to apply')));
  };
  dialog({
    title: `Pending changes (${list.length} server${list.length === 1 ? '' : 's'})`, wide: true,
    body: list.length ? h('div', { class: 'pend-list' },
      h('p', { class: 'muted', style: 'margin-top:0', text: 'Saved in the configuration file but not in effect on the running database yet. '
        + (restart ? `${restart} of them need${restart === 1 ? 's' : ''} a restart (do it in a quiet moment); the others a reload.` : 'A reload applies them; nobody is disconnected.') }),
      list.map(row)) : empty('Nothing pending', 'Every saved change is in effect.'),
    actions: (done) => [
      onSelect && list.length ? h('button', { class: 'btn', text: `Select these ${list.length} server${list.length === 1 ? '' : 's'}`, onclick: () => { done(); onSelect(list.map((s) => s.name)); } }) : null,
      h('span', { style: 'flex:1' }),
      h('button', { class: 'btn primary', text: 'Close', onclick: done })].filter(Boolean),
  });
}
