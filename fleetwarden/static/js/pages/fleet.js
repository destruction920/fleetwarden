// Fleet settings: defaults applied to every server unless a server sets its own value.
import { v1 } from '../api.js';
import { credentialSelect } from '../serverform.js';
import { h, icon, toast } from '../ui.js';
import { card, empty, pageHeader } from '../layout.js';

export async function renderFleetSettings({ store }) {
  const [fleet] = await Promise.all([store.loadFleet(), store.loadCredentials()]);
  const specs = store.catalog.settings.filter((s) => s.scope.includes('fleet'));
  const controls = {};
  const errs = {};
  const groups = {};
  specs.forEach((spec) => {
    const control = spec.type === 'credential' ? credentialSelect(spec, fleet.settings[spec.key], store.credentials) : spec.type === 'select'
      ? h('select', { id: `fs-${spec.key}` }, h('option', { value: '', text: '(not set)' }), spec.options.map((o) => h('option', { value: o.value, text: o.label, selected: fleet.settings[spec.key] === o.value })))
      : h('input', { id: `fs-${spec.key}`, type: spec.type === 'number' ? 'number' : 'text', value: fleet.settings[spec.key] || '', placeholder: spec.placeholder || '', min: spec.min, max: spec.max, spellcheck: 'false', autocomplete: 'off' });
    const err = h('div', { class: 'err', hidden: true });
    controls[spec.key] = control; errs[spec.key] = err;
    (groups[spec.group] ||= []).push(h('div', { class: 'field' }, h('label', { for: `fs-${spec.key}`, text: spec.label }), control, h('div', { class: 'hint', text: spec.description }), err));
  });
  const banner = h('div', { class: 'banner bad', hidden: true });
  const readOnly = !store.can('settings.manage');
  if (readOnly) Object.values(controls).forEach((c) => { c.disabled = true; });

  const save = h('button', { class: 'btn primary', text: 'Save defaults', disabled: readOnly, onclick: async () => {
    banner.hidden = true; Object.entries(errs).forEach(([k, e]) => { e.hidden = true; controls[k].classList.remove('bad'); });
    const settings = {};
    Object.entries(controls).forEach(([k, c]) => { if (c.value.trim()) settings[k] = c.value.trim(); });
    save.disabled = true;
    try { await v1.saveFleetSettings({ settings, custom: fleet.custom }); await store.loadFleet(); await store.refreshServers(); toast('Fleet defaults saved.', 'ok'); }
    catch (err) {
      if (errs[err.field]) { errs[err.field].replaceChildren(icon('warn', 14), err.message); errs[err.field].hidden = false; controls[err.field].classList.add('bad'); controls[err.field].focus(); }
      else { banner.replaceChildren(icon('warn'), h('div', { text: err.message })); banner.hidden = false; }
    } finally { save.disabled = readOnly; }
  } });

  return h('div', { class: 'page' },
    pageHeader({ trail: [['Home', '#/home'], ['Fleet settings']], title: 'Fleet settings', ic: 'settings', subtitle: 'Defaults for every server' }),
    h('p', { class: 'muted', style: 'margin:-4px 0 16px;max-width:720px', text: 'A server uses these values unless it has its own. Change a single server from its own settings pages.' }),
    banner,
    store.catalog.settings.length ? h('div', { class: 'form' }, Object.entries(groups).map(([g, fields]) => h('div', { class: 'fsec' }, h('h3', { text: g }), h('div', { class: 'grid2', style: 'margin-top:10px' }, fields))),
      h('div', { class: 'actionbar' }, save)) : card('', empty('Nothing to configure', '')));
}
