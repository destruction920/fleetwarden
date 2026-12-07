// Shared client state. The servers list is cached and refreshed on demand.
import { v1 } from './api.js';

export const store = {
  user: null, system: null, catalog: null, servers: [], fleet: null,
  async refreshServers() { this.servers = (await v1.servers()).servers; return this.servers; },
  credentials: [], credentialMeta: null,
  async loadCredentials() { const r = await v1.secrets(); this.credentials = r.credentials; this.credentialMeta = r; return r; },
  async loadFleet() { this.fleet = await v1.fleetSettings(); return this.fleet; },
  // What the signed-in person may do. With a server: on that server (the server view carries its own list).
  // Without: on all servers. canAnywhere: on at least one server (to decide whether a menu entry is offered).
  can(perm, server) {
    if (!this.user) return false;
    if (server) return (server.access || []).includes(perm);
    return ((this.user.access || {}).fleet || []).includes(perm);
  },
  canAnywhere(perm) { return !!this.user && ((this.user.access || {}).anywhere || []).includes(perm); },
};
