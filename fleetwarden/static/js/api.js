// Thin client for the portal's HTTP API.
export class ApiError extends Error {
  constructor(message, status, field, data) { super(message); this.status = status; this.field = field || null; this.data = data || {}; }
}

let onUnauthorized = () => {};
export function setUnauthorizedHandler(fn) { onUnauthorized = fn; }

// Every API answer carries the portal's build id. When it changes, this tab is running old screens.
let build = null; let stale = false; let onNewVersion = () => {};
export function setNewVersionHandler(fn) { onNewVersion = fn; }
export const isStale = () => stale;

export async function request(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    credentials: 'same-origin',
  });
  const seen = res.headers.get('X-Portal-Build');
  if (seen && !build) build = seen;
  else if (seen && seen !== build && !stale) { stale = true; onNewVersion(); }
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && !path.startsWith('/login') && !path.startsWith('/api/auth')) onUnauthorized();
  // the sign-in policy now asks for a step first (a new password, two-factor set-up): the page shows it
  if (res.status === 403 && Array.isArray(data.needs) && data.needs.length && !path.startsWith('/api/account')) { location.reload(); }
  // no message from the portal at all: a page newer than the portal's server (it was updated but not restarted yet)
  const fallback = res.status === 404 && !data.error ? 'The portal server does not know this action yet: it was updated but not restarted. Restart the portal, then try again.'
    : `Request failed (${res.status})`;
  if (!res.ok) throw new ApiError(data.error || fallback, res.status, data.field, data);
  return data;
}

export const api = {
  get: (p) => request('GET', p), post: (p, b = {}) => request('POST', p, b),
  patch: (p, b) => request('PATCH', p, b), put: (p, b) => request('PUT', p, b), del: (p) => request('DELETE', p),
};

const q = encodeURIComponent;
export const v1 = {
  catalog: () => api.get('/api/v1/catalog'),
  servers: () => api.get('/api/v1/servers'),
  server: (n) => api.get(`/api/v1/servers/${q(n)}`),
  createServer: (b) => api.post('/api/v1/servers', b),
  updateServer: (n, b) => api.patch(`/api/v1/servers/${q(n)}`, b),
  deleteServer: (n) => api.del(`/api/v1/servers/${q(n)}`),
  healthCheck: (n, background = false) => api.post(`/api/v1/servers/${q(n)}/health-check${background ? '?background=1' : ''}`),
  serverActivity: (n, limit = 20, p = {}) => api.get(`/api/v1/servers/${q(n)}/activity?${new URLSearchParams({ limit, ...p })}`),
  activity: (params = {}) => api.get(`/api/v1/activity?${new URLSearchParams(params)}`),
  fleetSettings: () => api.get('/api/v1/fleet/settings'),
  saveFleetSettings: (b) => api.put('/api/v1/fleet/settings', b),
  action: (n, a) => api.post(`/api/v1/servers/${q(n)}/actions/${q(a)}`),
  operation: (id) => api.get(`/api/v1/operations/${q(id)}`),
  metricsSettings: () => api.get('/api/v1/metrics/settings'),
  monitoringSettings: (n) => api.get(`/api/v1/servers/${q(n)}/monitoring-settings`),
  setMonitoringSettings: (n, b) => api.put(`/api/v1/servers/${q(n)}/monitoring-settings`, b),
  dbLoad: (n, p) => api.get(`/api/v1/servers/${q(n)}/db-load?${new URLSearchParams(p)}`),
  queryInsight: (n, order = 'total') => api.get(`/api/v1/servers/${q(n)}/query-insight?order=${q(order)}`),
  serverLogs: (n, days) => api.get(`/api/v1/servers/${q(n)}/server-logs${days ? '?days=' + days : ''}`),
  setServerLogsDays: (n, days) => api.put(`/api/v1/servers/${q(n)}/server-logs/settings`, { days }),
  fleetGroups: () => api.get('/api/v1/fleet/groups'),
  fleetViews: () => api.get('/api/v1/fleet/views'),
  saveFleetView: (body) => api.post('/api/v1/fleet/views', body),
  updateFleetView: (id, body) => api.put(`/api/v1/fleet/views/${encodeURIComponent(id)}`, body),
  deleteFleetView: (id) => api.del(`/api/v1/fleet/views/${encodeURIComponent(id)}`),
  createFleetGroup: (b) => api.post('/api/v1/fleet/groups', b),
  updateFleetGroup: (id, b) => api.put(`/api/v1/fleet/groups/${q(id)}`, b),
  deleteFleetGroup: (id) => api.del(`/api/v1/fleet/groups/${q(id)}`),
  fleetActionPreview: (b) => api.post('/api/v1/fleet/actions/preview', b),
  fleetAction: (b) => api.post('/api/v1/fleet/actions', b),
  fleetCompare: (b) => api.post('/api/v1/fleet/parameters/compare', b),
  fleetParamPreview: (b) => api.post('/api/v1/fleet/parameters/preview', b),
  fleetParamChange: (b) => api.post('/api/v1/fleet/parameters/changes', b),
  checkAllUpdates: (servers = []) => api.post('/api/v1/upgrades/check', { servers }),
  checkUpdates: (n) => api.post(`/api/v1/servers/${q(n)}/upgrades/check`, {}),
  repoPlan: (n, target) => api.post(`/api/v1/servers/${q(n)}/upgrades/repo-plan`, { target }),
  repoApply: (n, target) => api.post(`/api/v1/servers/${q(n)}/upgrades/repo`, { target }),
  repoUndo: (n) => api.post(`/api/v1/servers/${q(n)}/upgrades/repo-undo`, {}),
  diagnose: (n) => api.post(`/api/v1/servers/${q(n)}/diagnose`, {}),
  troubleshoot: (n, section) => api.get(`/api/v1/servers/${q(n)}/troubleshoot/${q(section)}`),
  createQueryStatsExtension: (n) => api.post(`/api/v1/servers/${q(n)}/query-insight/extension`, {}),
  alerts: (p = {}) => api.get(`/api/v1/alerts?${new URLSearchParams(p)}`),
  acknowledgeAlert: (id) => api.post(`/api/v1/alerts/${q(id)}/acknowledge`, {}),
  alertRules: (server = '') => api.get(`/api/v1/alert-rules${server ? '?server=' + q(server) : ''}`),
  createAlertRule: (b) => api.post('/api/v1/alert-rules', b),
  updateAlertRule: (id, b) => api.put(`/api/v1/alert-rules/${q(id)}`, b),
  deleteAlertRule: (id) => api.del(`/api/v1/alert-rules/${q(id)}`),
  testAlertRule: (id) => api.post(`/api/v1/alert-rules/${q(id)}/test`, {}),
  alertContacts: () => api.get('/api/v1/alert-contacts'),
  createAlertContact: (b) => api.post('/api/v1/alert-contacts', b),
  updateAlertContact: (id, b) => api.put(`/api/v1/alert-contacts/${q(id)}`, b),
  deleteAlertContact: (id) => api.del(`/api/v1/alert-contacts/${q(id)}`),
  testAlertContact: (b) => api.post('/api/v1/alert-contacts/test', b),
  saveAlertSmtp: (b) => api.put('/api/v1/alert-smtp', b),
  testAlertSmtp: () => api.post('/api/v1/alert-smtp/test', {}),
  alertPolicies: () => api.get('/api/v1/alert-policies'),
  saveAlertPolicies: (b) => api.put('/api/v1/alert-policies', b),
  alertSilences: () => api.get('/api/v1/alert-silences'),
  createAlertSilence: (b) => api.post('/api/v1/alert-silences', b),
  endAlertSilence: (id) => api.del(`/api/v1/alert-silences/${q(id)}`),
  tuning: (n) => api.get(`/api/v1/servers/${q(n)}/tuning`),
  currentOperation: () => api.get('/api/v1/operations/current'),
  operations: () => api.get('/api/v1/operations?limit=30'),
  parameters: (n, how = '') => api.get(`/api/v1/servers/${q(n)}/parameters${how ? '?' + how + '=1' : ''}`),
  changeParameters: (n, params, oldValues, apply = 'none') => api.post(`/api/v1/servers/${q(n)}/parameters/changes`, { params, old_values: oldValues, apply }),
  parameterHistory: (n) => api.get(`/api/v1/servers/${q(n)}/parameters/history`),
  people: () => api.get('/api/users'),
  makeFolder: (parent, name) => api.post('/api/v1/files/folder', { parent, name }),
  backups: (n) => api.get(`/api/v1/servers/${q(n)}/backups`),
  backupRequirements: (n) => api.get(`/api/v1/servers/${q(n)}/backups/requirements`),
  backupPreview: (n, spec) => api.post(`/api/v1/servers/${q(n)}/backups/preview`, spec),
  startBackup: (n, spec) => api.post(`/api/v1/servers/${q(n)}/backups`, spec),
  verifyBackup: (n, id) => api.post(`/api/v1/servers/${q(n)}/backups/${q(id)}/verify`),
  upgrades: (n) => api.get(`/api/v1/servers/${q(n)}/upgrades`),
  upgradesCached: (n) => api.get(`/api/v1/servers/${q(n)}/upgrades?cached=1`),
  upgradePrecheck: (n, b) => api.post(`/api/v1/servers/${q(n)}/upgrades/precheck`, b),
  startUpgrade: (n, b) => api.post(`/api/v1/servers/${q(n)}/upgrades`, b),
  refreshPackages: (n) => api.post(`/api/v1/servers/${q(n)}/upgrades/refresh`),
  backupLog: (n, id) => api.get(`/api/v1/servers/${q(n)}/backups/${q(id)}/log`),
  deleteBackup: (n, id) => api.del(`/api/v1/servers/${q(n)}/backups/${q(id)}`),
  warmViews: (n) => api.post(`/api/v1/servers/${q(n)}/views/warm`),
  createReaderUser: (n, username) => api.post(`/api/v1/servers/${q(n)}/reader-user`, { username }),
  createUser: (b) => api.post('/api/users', b),
  updateUser: (n, b) => api.put(`/api/users/${q(n)}`, b),
  deleteUser: (n) => api.del(`/api/users/${q(n)}`),
  createRole: (b) => api.post('/api/roles', b),
  updateRole: (id, b) => api.put(`/api/roles/${q(id)}`, b),
  deleteRole: (id) => api.del(`/api/roles/${q(id)}`),
  testConnection: (n) => api.post(`/api/v1/servers/${q(n)}/test-connection`),
  logsRange: (n, since, until, templates = false) => api.get(`/api/v1/servers/${q(n)}/logs?since=${since}&until=${until}${templates ? '&templates=1' : ''}`),
  metrics: (n, range, o = {}) => api.get(`/api/v1/servers/${q(n)}/metrics?${o.since ? `since=${o.since}&until=${o.until}` : `range=${q(range)}`}${o.agg ? `&agg=${o.agg}` : ''}${o.step ? `&step=${o.step}` : ''}`),
  collectMetrics: (n) => api.post(`/api/v1/servers/${q(n)}/metrics/collect`),
  connect: (n) => api.get(`/api/v1/servers/${q(n)}/connect`),
  networking: (n, how = '') => api.get(`/api/v1/servers/${q(n)}/networking${how ? '?' + how + '=1' : ''}`),
  accessRules: (n) => api.get(`/api/v1/servers/${q(n)}/networking/rules`),
  setAccessRules: (n, rules, basedOn) => api.put(`/api/v1/servers/${q(n)}/networking/rules`, { rules, based_on: basedOn }),
  setAccountHost: (n, user, oldHost, newHost) => api.put(`/api/v1/servers/${q(n)}/networking/account-host`, { user, old_host: oldHost, new_host: newHost }),
  databases: (n, how = '') => api.get(`/api/v1/servers/${q(n)}/databases${how ? '?' + how + '=1' : ''}`),
  logs: (n, lines) => api.get(`/api/v1/servers/${q(n)}/logs?lines=${lines}`),
  browseFiles: (path) => api.get('/api/v1/files' + (path ? `?path=${encodeURIComponent(path)}` : '')),
  secrets: () => api.get('/api/v1/secrets'),
  createSecret: (b) => api.post('/api/v1/secrets', b),
  updateSecret: (id, b) => api.patch(`/api/v1/secrets/${q(id)}`, b),
  deleteSecret: (id) => api.del(`/api/v1/secrets/${q(id)}`),
  rotateSecretsKey: () => api.post('/api/v1/secrets/rotate-key'),
  credentials: () => api.get('/api/v1/credentials'),
  saveCredentials: (b) => api.put('/api/v1/credentials', b),
};

// signing in, own account, and the user administrator's sign-in tools
export const auth = {
  status: () => api.get('/api/auth/status'),
  setup: (b) => api.post('/api/setup', b),
  login: (b) => api.post('/login', b),
  loginCode: (code) => api.post('/login/mfa', { code }),
  logout: () => api.post('/logout'),
  forgot: (login) => api.post('/api/auth/forgot', { login }),
  recover: (login, key, password) => api.post('/api/auth/recover', { login, key, password }),
  newRecoveryKey: (password) => api.post('/api/account/recovery-key', { password }),
  tourSeen: () => api.post('/api/auth/tour-seen', {}),
  link: (token) => api.get(`/api/auth/link/${q(token)}`),
  reset: (token, password) => api.post('/api/auth/reset', { token, password }),
  accept: (b) => api.post('/api/auth/accept', b),
  requestAccess: (b) => api.post('/api/auth/request-access', b),
  account: () => api.get('/api/account'),
  saveAccount: (b) => api.put('/api/account', b),
  changePassword: (current, password) => api.post('/api/account/password', { current, password }),
  mfaStart: () => api.post('/api/account/mfa/start'),
  mfaConfirm: (code) => api.post('/api/account/mfa/confirm', { code }),
  mfaOff: (password) => api.post('/api/account/mfa/off', { password }),
  mfaCodes: (password) => api.post('/api/account/mfa/codes', { password }),
  endSessions: (id) => api.post('/api/account/sessions/end', id ? { id } : {}),
  policy: () => api.get('/api/auth/policy'),
  savePolicy: (b) => api.put('/api/auth/policy', b),
  access: () => api.get('/api/users/access'),
  setupProgress: () => api.get('/api/setup-progress'),
  invite: (b) => api.post('/api/users/invite', b),
  revokeInvite: (id) => api.del(`/api/users/invites/${q(id)}`),
  approve: (id, grants) => api.post(`/api/users/requests/${q(id)}/approve`, { grants }),
  reject: (id) => api.post(`/api/users/requests/${q(id)}/reject`),
  resetLink: (u, email) => api.post(`/api/users/${q(u)}/reset-link`, { email }),
  unlock: (u) => api.post(`/api/users/${q(u)}/unlock`),
  disable: (u) => api.post(`/api/users/${q(u)}/disable`),
  enable: (u) => api.post(`/api/users/${q(u)}/enable`),
  mfaReset: (u) => api.post(`/api/users/${q(u)}/mfa-reset`),
  signOut: (u) => api.post(`/api/users/${q(u)}/sign-out`),
};
