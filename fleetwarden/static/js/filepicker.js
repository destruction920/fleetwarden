// "Browse..." dialog: lets an administrator pick a file on the machine that runs the portal.
import { v1 } from './api.js';
import { dialog, h, icon } from './ui.js';

const size = (n) => (n == null ? '' : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`);

// Choose a folder (for example where backups are kept): open folders, then "Use this folder"; "New folder" makes one.
export function pickFolder({ title = 'Choose a folder', startAt = '' } = {}) { return pickFile({ title, startAt, folders: true }); }

// Resolves to the chosen path, or null when cancelled.
export function pickFile({ title = 'Choose a file', startAt = '', folders = false } = {}) {
  return new Promise((resolve) => {
    let chosen = null;
    let closeFn = () => {};
    const pathInput = h('input', { type: 'text', 'aria-label': 'Folder', spellcheck: 'false', autocomplete: 'off' });
    const rootsEl = h('div', { class: 'roots' });
    const list = h('div', { class: 'files', role: 'listbox', 'aria-label': 'Files and folders' });
    const chosenEl = h('div', { class: 'chosen', text: folders ? '' : 'No file selected.' });
    let here = null;
    const noteEl = h('div', { class: 'note', text: 'These are files on the machine that runs the portal, not on the computer in front of you.' });
    const useBtn = h('button', { class: 'btn primary', text: folders ? 'Use this folder' : 'Select', disabled: true, onclick: () => { closeFn(); resolve(folders ? here : chosen); } });
    const newBtn = folders ? h('button', { class: 'btn', type: 'button', onclick: async () => {
      const box = h('input', { placeholder: 'New folder name', spellcheck: 'false', 'aria-label': 'New folder name' });
      const ok = h('button', { class: 'btn primary', type: 'button', text: 'Create', onclick: async () => {
        try { const r = await v1.makeFolder(here, box.value); open(r.path); } catch (err) { chosenEl.textContent = err.message; }
      } });
      box.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); ok.click(); } });
      chosenEl.replaceChildren(h('div', { class: 'inputrow' }, box, ok)); box.focus();
    } }, icon('plus', 14), 'New folder') : null;
    const msg = (text) => h('div', { class: 'empty', style: 'padding:20px', text });

    const select = (path) => {
      if (folders) return;
      chosen = path; chosenEl.textContent = path ? `Selected: ${path}` : 'No file selected.'; useBtn.disabled = !path;
    };

    async function open(path) {
      list.replaceChildren(msg('Loading...'));
      let data;
      try { data = await v1.browseFiles(path); } catch (err) { list.replaceChildren(msg(err.message)); return; }
      pathInput.value = data.path;
      here = data.path;
      if (folders) { chosenEl.textContent = `Folder: ${data.path}`; useBtn.disabled = false; }
      select(null);
      rootsEl.replaceChildren(
        h('button', { class: 'btn', onclick: () => open(data.home) }, icon('home', 14), 'Home'),
        ...(data.roots.length > 1 ? data.roots.map((r) => h('button', { class: 'btn', text: r, onclick: () => open(r) })) : []), newBtn);
      const rows = [];
      if (data.parent) rows.push(h('button', { class: 'row', onclick: () => open(data.parent) }, icon('chevron', 14), h('span', { class: 'nm', text: '.. (up one folder)' })));
      data.entries.filter((e) => !folders || e.type === 'dir').forEach((e) => {
        const row = h('button', { class: 'row', role: 'option', title: e.path }, icon(e.type === 'dir' ? 'server' : 'list', 14), h('span', { class: 'nm', text: e.name }), h('span', { class: 'sz', text: size(e.size) }));
        if (e.type === 'dir') row.addEventListener('click', () => open(e.path));
        else {
          row.addEventListener('click', () => { list.querySelectorAll('.row.sel').forEach((n) => n.classList.remove('sel')); row.classList.add('sel'); select(e.path); });
          row.addEventListener('dblclick', () => { closeFn(); resolve(e.path); });
        }
        rows.push(row);
      });
      if (!data.entries.length) rows.push(msg('This folder is empty.'));
      if (data.truncated) rows.push(h('div', { class: 'note', style: 'padding:8px 12px', text: 'Only the first entries are shown. Type a more specific folder above.' }));
      list.replaceChildren(...rows);
    }

    pathInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); open(pathInput.value); } });
    dialog({
      title,
      body: h('div', { class: 'picker' }, h('div', { class: 'bar' }, pathInput, h('button', { class: 'btn', text: 'Go', onclick: () => open(pathInput.value) })), rootsEl, list, chosenEl, noteEl),
      actions: (close) => { closeFn = close; return [h('button', { class: 'btn', text: 'Cancel', onclick: () => { close(); resolve(null); } }), useBtn]; },
    });
    const dlgs = document.querySelectorAll('.overlay .dialog');
    if (dlgs.length) dlgs[dlgs.length - 1].classList.add('wide');
    open(startAt);
  });
}
