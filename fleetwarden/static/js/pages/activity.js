import { v1 } from '../api.js';
import { h, remember, remembered, segPicker } from '../ui.js';
import { activityText, card, empty, pageHeader } from '../layout.js';

const TYPES = [['', 'All operations'], ['server_created', 'Server created'], ['server_updated', 'Server updated'], ['server_deleted', 'Server deleted'],
  ['fleet_settings_updated', 'Fleet settings'], ['control', 'Start / stop'], ['set_params', 'Parameter changes'], ['sql_reader', 'SQL reader'], ['connection_test', 'Connection tests'],
  ['user_created', 'Users added'], ['user_updated', 'Users changed']];
const PAGE = 25;

export async function renderActivity() {
  let type = '', offset = 0;
  let hours = remembered('fleetwarden.fleetActivityRange', 168);
  const body = h('div');
  const draw = async () => {
    const params = { limit: PAGE, offset }; if (type) params.type = type; if (hours) params.hours = hours;
    const { entries, total } = await v1.activity(params);
    body.replaceChildren(card('', entries.length ? h('div', {},
      h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, ['When', 'Operation', 'Servers', 'User', 'Result'].map((t) => h('th', { text: t })))),
        h('tbody', {}, entries.map((e) => h('tr', {}, h('td', { text: new Date(e.ts * 1000).toLocaleString() }), h('td', { style: 'white-space:normal', text: activityText(e) + (e.status && e.status !== 'success' && (e.error || e.reason) ? ` (${e.error || e.reason})` : '') }),
          h('td', { text: (e.hosts || []).join(', ') || '-' }), h('td', { text: e.user || '-' }),
          h('td', {}, h('span', { class: `chip ${e.status === 'success' ? 'ok' : 'bad'}`, text: e.status || '-' }))))))),
      h('div', { style: 'display:flex;gap:10px;align-items:center;padding:12px 16px;border-top:1px solid var(--border)' },
        h('span', { class: 'muted', text: `${offset + 1}-${offset + entries.length} of ${total}` }),
        h('button', { class: 'btn', style: 'margin-left:auto', disabled: offset === 0, onclick: () => { offset = Math.max(0, offset - PAGE); draw(); }, text: 'Previous' }),
        h('button', { class: 'btn', disabled: offset + PAGE >= total, onclick: () => { offset += PAGE; draw(); }, text: 'Next' })))
      : empty('No activity in this period', 'Operations performed in the portal are recorded here. Choose a longer period to see older ones.')));
  };
  await draw();
  return h('div', { class: 'page' },
    pageHeader({ trail: [['Home', '#/home'], ['Activity log']], title: 'Activity log', ic: 'list', subtitle: 'Every change made through the portal' }),
    h('div', { class: 'filters', style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap' },
      segPicker([[24, '24 hours'], [168, '7 days'], [720, '30 days'], [2160, '90 days'], [0, 'All']], hours,
        (v) => { hours = v; remember('fleetwarden.fleetActivityRange', v); offset = 0; draw(); }, 'Activity period'),
      h('select', { 'aria-label': 'Filter by operation', onchange: (e) => { type = e.target.value; offset = 0; draw(); } },
        TYPES.map(([v, l]) => h('option', { value: v, text: l })))), body);
}
