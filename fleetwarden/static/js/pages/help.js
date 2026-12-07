// Help: the user guides from docs/, in the portal. The same files are the project's documentation, so a screen only
// says what it must and links here for the rest.
import { api } from '../api.js';
import { h, icon } from '../ui.js';
import { card, empty, pageHeader } from '../layout.js';
import { renderMarkdown } from '../markdown.js';

let index = null;
const pages = async () => (index ||= (await api.get('/api/help')).pages);

// one guide (also used on the sign-in screens, where the portal's menu is not there)
export async function helpArticle(slug) {
  try {
    const page = await api.get(`/api/help/${encodeURIComponent(slug)}`);
    const body = renderMarkdown(page.markdown);
    const first = body.querySelector('h1');
    if (first) first.remove();                 // the page header shows the title
    return { title: page.title, body };
  } catch (e) {
    return { title: 'Help', body: empty('This help page is not available', e.message) };
  }
}

export async function renderHelp({ params }) {
  const list = await pages();
  const slug = params && params[0] ? params[0] : (list[0] || {}).slug;
  const page = h('div', { class: 'page help-page' });
  if (!slug) {
    page.append(pageHeader({ trail: [['Home', '#/home'], ['Help']], title: 'Help', ic: 'info' }),
      card('', empty('No help pages here', 'This installation was made without the documentation.')));
    return page;
  }
  const { title, body } = await helpArticle(slug);
  const toc = h('nav', { class: 'help-toc', 'aria-label': 'Help topics' },
    list.map((p) => h('a', { href: `#/help/${p.slug}`, class: p.slug === slug ? 'on' : '', 'aria-current': p.slug === slug ? 'page' : null, text: p.title })));
  page.append(
    pageHeader({ trail: [['Home', '#/home'], ['Help', `#/help/${list[0].slug}`], [title]], title, ic: 'info' }),
    h('div', { class: 'help-layout' }, toc, h('article', { class: 'help-body card' }, body)));
  return page;
}

export const helpLink = (slug, text = 'Learn more') => h('a', { class: 'help-link', href: `#/help/${slug}` }, icon('info', 13), text);
