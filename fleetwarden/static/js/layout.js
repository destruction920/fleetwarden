import { h, icon, setTitle } from './ui.js';

export function crumbs(items) {
  const nodes = [];
  items.forEach(([label, href], i) => {
    if (i) nodes.push(h('span', { class: 'sep', text: '/' }));
    nodes.push(href ? h('a', { href, text: label }) : h('span', { text: label }));
  });
  return h('nav', { class: 'crumbs', 'aria-label': 'Breadcrumb' }, nodes);
}

export function pageHeader({ trail, title, subtitle, ic, extra }) {
  setTitle(title);
  return h('div', {},
    crumbs(trail),
    h('div', { class: 'title' }, ic ? h('span', { class: 'rtype' }, icon(ic, 20)) : null,
      h('h1', { text: title }), subtitle ? h('span', { class: 'sub', text: subtitle }) : null, extra));
}

export function cmd(label, ic, onclick, opts = {}) {
  return h('button', { class: `cmd ${opts.kind || ''}`, onclick, disabled: opts.disabled, title: opts.title }, ic ? icon(ic) : null, label);
}
export const divider = () => h('span', { class: 'div' });

export function kv(rows) {
  return h('dl', { class: 'kv', style: 'margin:0' }, rows.map(([k, v]) =>
    h('div', { class: 'row' }, h('dt', { text: k }), h('dd', {}, v == null || v === '' ? h('span', { class: 'muted', text: 'Not set' }) : v))));
}

export function card(title, body, right) {
  const head = title || right ? h('div', { class: 'hd' }, title, right ? h('span', { class: 'muted' }, right) : null) : null;   // no empty strip above an untitled card
  return h('section', { class: 'card' }, head, body);
}

export function empty(title, text, action) {
  return h('div', { class: 'empty' }, h('h3', { text: title }), h('div', { text }), action || null);
}

/** What went wrong, why, and what to do - from the API's diagnosis object. */
export function diagnosisBlock(d, fallbackText) {
  if (!d) return fallbackText ? h('div', { class: 'banner bad' }, icon('warn'), h('div', { text: fallbackText })) : null;
  return h('div', { class: 'banner bad', style: 'display:block' },
    h('div', { style: 'display:flex;gap:10px;align-items:center;margin-bottom:6px' }, icon('warn'), h('strong', { text: d.title }), h('span', { class: 'chip', text: d.category })),
    h('div', { style: 'margin:0 0 8px 26px', text: d.explanation }),
    d.fixes.length ? h('div', { style: 'margin-left:26px' }, h('div', { class: 'muted', style: 'font-weight:600;margin-bottom:2px', text: 'How to fix it' }),
      h('ul', { style: 'margin:0;padding-left:18px' }, d.fixes.map((f) => h('li', { text: f })))) : null);
}

// What an activity entry means, in plain words ("stopped the database", "changed 2 parameters: ...").
const DB_ACTIONS = { start: 'started the database', stop: 'stopped the database', restart: 'restarted the database', reload: 'reloaded the configuration' };
const CHANGED = { settings: 'properties', custom: 'tags', enabled: 'fleet operations', passwords: 'saved passwords', db_logins: 'database sign-in',
  login: 'SSH login', key_passphrase: 'key passphrase', name: 'name', connection: 'connection', address: 'address', engine: 'engine', version: 'version' };
export function activityText(e) {
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  switch (e.type) {
    case 'control': return DB_ACTIONS[e.action] || `ran ${e.action}`;
    case 'set_params': {
      const c = e.changes || [];
      // old -> new, as the server had it before the change
      const was = (x) => { const o = x.old_values && Object.values(x.old_values)[0]; return o != null && o !== '' ? `${o} → ` : ''; };
      const waits = e.waits_for_restart || [];
      const how = e.applied === 'restart' ? ' (applied by a restart)'
        : waits.length ? (waits.length === c.length ? ' (saved; waits for a restart)' : ` (others applied by a reload; ${waits.join(', ')} waits for a restart)`)
          : e.applied === 'reload' ? ' (applied by a reload)' : '';
      return `changed ${plural(c.length, 'parameter', 'parameters')}${c.length ? ': ' + c.slice(0, 3).map((x) => `${x.name}: ${was(x)}${x.new_value}`).join(', ') + (c.length > 3 ? ', ...' : '') : ''}${how}`;
    }
    case 'backup': return `took a ${({ database: `backup of database ${e.database || ''}`, all: 'backup of all databases', cluster: 'full cluster backup' })[e.kind] || 'backup'}${e.size ? ` (${(e.size / 1048576).toFixed(1)} MB)` : ''}`;
    case 'backup_verified': return 'checked a backup';
    case 'package_lists_refreshed': return 'refreshed the package lists';
    case 'upgrade': {
      const span = e.from && e.to ? ` from ${e.from} to ${e.to}` : '';
      const after = e.backup ? ', after a backup of every database' : '';
      if (e.kind === 'downgrade') return `downgraded the database${span} (back to an earlier build of the same version${after})`;
      return `updated the database${span} (${e.kind === 'major' ? 'major version upgrade' : 'minor update'}${after})`;
    }
    case 'network_access': {
      if (e.action === 'account_host') return `changed where ${e.account} may connect from: ${e.old_host} → ${e.new_host}`;
      const parts = [...(e.added || []).map((x) => `added ${x.replace(/\t/g, ' ')}`), ...(e.removed || []).map((x) => `removed ${x.replace(/\t/g, ' ')}`)];
      if (!parts.length && e.reordered) parts.push('changed the order');
      return `changed the access rules (pg_hba.conf)${parts.length ? ': ' + parts.join('; ') : ''}`;
    }
    case 'upgrade_validated': {
      const to = e.target ? ' to ' + String(e.target).split('-')[0] : '';
      const kind = e.kind === 'major' ? `a major upgrade${to}` : e.kind === 'downgrade' ? `going back${to}` : `a minor update${to}`;
      return `validated ${kind}`;
    }
    case 'backup_deleted': return `deleted the backup ${e.backup || ''}`.trim();
    case 'server_created': return 'registered the server';
    case 'server_updated': {
      const what = [...new Set((e.changes || []).map((k) => CHANGED[k] || k.replace(/_/g, ' ')))];
      if (what.length === 1 && what[0] === 'fleet operations') {
        if (e.enabled === true) return 'included the server in fleet operations (checks, metrics and operations run again)';
        if (e.enabled === false) return 'excluded the server from fleet operations (no checks, metrics or operations)';
        return 'changed whether the server is in fleet operations';      // older entries did not keep which way
      }
      if (e.renamed_from && what.length === 1 && what[0] === 'name') return `renamed the server from ${e.renamed_from}`;
      // before -> after for each field (passwords, keys and saved logins are only named)
      if ((e.diff || []).length) {
        const shown = (v) => (v === '' || v == null ? '(not set)' : v);
        const parts = e.diff.map((d) => (d.secret ? `${d.field} (hidden)` : `${d.field} ${shown(d.old)} → ${shown(d.new)}`));
        if (e.renamed_from) parts.unshift(`name ${e.renamed_from} → ${(e.hosts || [])[0] || ''}`);
        return `changed ${parts.join('; ')}`;
      }
      // entries saved before the portal kept old and new values (only which fields changed)
      return what.length ? `changed ${what.join(', ')}${e.diff ? '' : ' (old and new values were not recorded then)'}` : 'changed the server';
    }
    case 'server_deleted': return 'removed the server';
    case 'monitoring_settings_changed': return `changed the monitoring settings: ${(e.diff || []).map((d) => `${d.field} ${d.old} → ${d.new}`).join('; ')}`;
    case 'diagnose': return `ran Diagnose and solve problems${e.found && (e.found.bad || e.found.warn) ? `: ${e.found.bad || 0} problems, ${e.found.warn || 0} warnings` : ': nothing wrong found'}`;
    case 'server_log_downloaded': return `downloaded the server log ${e.file || ''}`.trim();
    case 'updates_checked': return e.error ? `checked for updates: ${e.error}` : `checked for updates on ${e.source}: ${(e.versions || []).length ? `newer stable version${e.versions.length === 1 ? '' : 's'} ${e.versions.join(', ')}` : 'no newer stable version'}`;
    case 'repository_changed': return `made PostgreSQL ${e.target} available${e.action === 'add' ? ` (added ${e.file})` : e.action === 'enable' ? ` (switched on in ${e.file})` : ' (refreshed the package lists)'}; nothing was installed`;
    case 'repository_restored': return `undid making PostgreSQL ${e.target} available${e.file ? ` (${e.file})` : ''}`;
    case 'alert_rule_created': return `created the alert rule "${e.rule}" (${e.condition}${(e.hosts || []).length ? '' : ', all servers'})`;
    case 'alert_rule_deleted': return `deleted the alert rule "${e.rule}" (${e.condition})`;
    case 'alert_rule_changed': return `changed the alert rule "${e.rule}"${(e.diff || []).length ? ': ' + e.diff.map((d) => (d.secret ? `${d.field} (hidden)` : `${d.field} ${d.old} → ${d.new}`)).join('; ') : ''}`;
    case 'query_stats_enabled': return 'turned on query statistics (pg_stat_statements)';
    case 'alert_acknowledged': return `acknowledged the alert "${e.rule}"`;
    case 'connection_test': return 'ran a connection test';
    case 'sql_reader': return `ran read-only SQL${e.sql ? ': ' + String(e.sql).replace(/\s+/g, ' ').slice(0, 60) : ''}`;
    case 'query': return 'ran a query';
    case 'reader_user_created': return `created the read-only database user ${e.database_user || ''}`.trim();
    case 'credential_created': return `saved the credential ${e.credential || ''}`.trim();
    case 'credential_updated': return `changed the credential ${e.credential || ''}`.trim();
    case 'credential_deleted': return `deleted the credential ${e.credential || ''}`.trim();
    case 'credential_key_rotated': return 'rotated the encryption key of saved credentials';
    case 'fleet_settings_updated': return 'changed fleet settings';
    case 'user_created': return `added the user ${e.target || ''}`.trim();
    case 'user_updated': return `changed the user ${e.target || ''}${(e.changes || []).includes('grants') ? ' (access)' : (e.changes || []).includes('password') ? ' (password)' : ''}`.trim();
    case 'user_deleted': return `removed the user ${e.target || ''}`.trim();
    case 'role_created': return `created the role ${e.target || ''}`.trim();
    case 'role_updated': return `changed the role ${e.target || ''}`.trim();
    case 'role_deleted': return `deleted the role ${e.target || ''}`.trim();
    case 'password_reset_requested': return 'asked for a password reset email';
    case 'alert_email_test': return `sent a test email${e.to ? ' to ' + e.to : ''}`;
    default: return String(e.type || 'activity').replace(/_/g, ' ');
  }
}

// One line: "admin stopped the database", or "admin tried to stop the database: failed - <reason>".
// withServer: also name the server (lists that span several servers).
export function activityLine(e, { withServer = true } = {}) {
  const who = e.user || 'system';
  let text = activityText(e);
  const where0 = withServer && e.hosts && e.hosts.length ? ` on ${e.hosts.join(', ')}` : '';
  if (e.type === 'upgrade_validated') {           // a validation does not fail: it finds what is in the way, or nothing
    return `${who} ${text}${where0}: ${e.status === 'success' ? 'every check passed' : `found problems${e.problems && e.problems.length ? ' - ' + e.problems.join(', ') : ''} (nothing was changed)`}`;
  }
  if (e.status && e.status !== 'success') {
    text = `tried to ${text.replace(/^(started|stopped|restarted|reloaded|changed|ran|registered|removed|created|saved|deleted|added|rotated|took|checked|updated|downgraded)\b/, (w) =>
      ({ started: 'start', stopped: 'stop', restarted: 'restart', reloaded: 'reload', changed: 'change', ran: 'run', registered: 'register',
        removed: 'remove', created: 'create', saved: 'save', deleted: 'delete', added: 'add', rotated: 'rotate', took: 'take', checked: 'check', updated: 'update', downgraded: 'downgrade' })[w])}`;
  }
  const where = withServer && e.hosts && e.hosts.length ? ` on ${e.hosts.join(', ')}` : '';
  const failed = e.status && e.status !== 'success' ? `: failed${e.error || e.reason ? ' - ' + (e.error || e.reason) : ''}` : '';
  return `${who} ${text}${where}${failed}`;
}
