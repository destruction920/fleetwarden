// Markdown to DOM for the Help section: the subset docs/ uses (headings, paragraphs, lists, tables, code, emphasis,
// links). Everything is built as elements and text nodes, never as HTML, so a document cannot inject markup.
import { h } from './ui.js';

// [text](target): a guide in docs/ opens in Help, a web address in a new tab, anything else stays plain text
function linkTo(text, target) {
  const doc = target.match(/^([a-z0-9-]+)\.md(?:#.*)?$/);
  if (doc) return h('a', { href: `#/help/${doc[1]}` }, ...inline(text));
  if (/^https?:\/\//.test(target)) return h('a', { href: target, target: '_blank', rel: 'noopener noreferrer' }, ...inline(text));
  return h('span', {}, ...inline(text));
}

const INLINE = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\*[^*\s][^*]*\*)|(\[[^\]]+\]\([^)\s]+\))|(<https?:\/\/[^>\s]+>)/g;

function inline(text) {
  const out = [];
  let at = 0;
  for (const m of text.matchAll(INLINE)) {
    if (m.index > at) out.push(text.slice(at, m.index));
    const t = m[0];
    if (m[1]) out.push(h('code', { text: t.slice(1, -1) }));
    else if (m[2]) out.push(h('strong', {}, ...inline(t.slice(2, -2))));
    else if (m[3]) out.push(h('em', {}, ...inline(t.slice(1, -1))));
    else if (m[4]) { const [, label, target] = t.match(/^\[([^\]]+)\]\(([^)\s]+)\)$/); out.push(linkTo(label, target)); }
    else out.push(linkTo(t.slice(1, -1), t.slice(1, -1)));
    at = m.index + t.length;
  }
  if (at < text.length) out.push(text.slice(at));
  return out;
}

const cells = (line) => line.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
const slugOf = (text) => text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');

export function renderMarkdown(src) {
  const lines = src.replace(/\r\n/g, '\n').split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }
    const fence = line.match(/^```(\w*)/);
    if (fence) {
      const body = [];
      for (i += 1; i < lines.length && !lines[i].startsWith('```'); i += 1) body.push(lines[i]);
      i += 1;
      out.push(h('pre', { class: 'md-code' }, h('code', { text: body.join('\n') })));
      continue;
    }
    const head = line.match(/^(#{1,4})\s+(.*)$/);
    if (head) {
      const level = head[1].length;
      out.push(h(`h${level}`, { id: slugOf(head[2]) }, ...inline(head[2])));
      i += 1;
      continue;
    }
    if (line.trim().startsWith('|') && i + 1 < lines.length && /^\s*\|?\s*:?-{3,}/.test(lines[i + 1])) {
      const header = cells(line);
      const rows = [];
      for (i += 2; i < lines.length && lines[i].trim().startsWith('|'); i += 1) rows.push(cells(lines[i]));
      out.push(h('div', { class: 'md-table' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, header.map((c) => h('th', {}, ...inline(c))))),
        h('tbody', {}, rows.map((r) => h('tr', {}, r.map((c) => h('td', {}, ...inline(c)))))))));
      continue;
    }
    const item = line.match(/^(\s*)([-*]|\d+\.)\s+(.*)$/);
    if (item) {
      const ordered = /\d/.test(item[2]);
      const items = [];
      while (i < lines.length) {
        const m = lines[i].match(/^(\s*)([-*]|\d+\.)\s+(.*)$/);
        if (m) { items.push(m[3]); i += 1; continue; }
        if (lines[i].trim() && /^\s{2,}/.test(lines[i]) && items.length) { items[items.length - 1] += ` ${lines[i].trim()}`; i += 1; continue; }
        break;
      }
      out.push(h(ordered ? 'ol' : 'ul', {}, items.map((t) => h('li', {}, ...inline(t)))));
      continue;
    }
    if (line.startsWith('>')) {
      const body = [];
      for (; i < lines.length && lines[i].startsWith('>'); i += 1) body.push(lines[i].replace(/^>\s?/, ''));
      out.push(h('blockquote', {}, ...inline(body.join(' '))));
      continue;
    }
    const para = [];
    for (; i < lines.length && lines[i].trim() && !/^(#{1,4}\s|```|\s*([-*]|\d+\.)\s|\||>)/.test(lines[i]); i += 1) para.push(lines[i].trim());
    if (!para.length) { para.push(line.trim()); i += 1; }
    out.push(h('p', {}, ...inline(para.join(' '))));
  }
  return h('div', { class: 'md' }, out);
}
