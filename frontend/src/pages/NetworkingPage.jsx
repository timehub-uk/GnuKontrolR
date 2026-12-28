import { useState, useEffect, useCallback } from 'react';
import {
  Network, Globe, Shield, RefreshCw, X, Wifi,
  ArrowUp, ArrowDown, 
  BookOpen, Code2, Lock, Tag, ChevronRight, ShieldOff,
} from 'lucide-react';
import { Link } from 'react-router-dom';
import api from '../utils/api';
import { toast } from '../utils/toast';
import DomainAccessRules from '../components/DomainAccessRules';

// ── Tabs ──────────────────────────────────────────────────────────────────────
const TABS = [
  { id: 'overview',    label: 'Overview',      icon: Network   },
  { id: 'domain-acl',  label: 'Domain Rules',  icon: ShieldOff },
  { id: 'api',         label: 'API Reference', icon: BookOpen  },
];

// ── Section card ──────────────────────────────────────────────────────────────
function Card({ icon: Icon, title, children, action }) {
  return (
    <div className="bg-panel-card border border-panel-subtle rounded-2xl overflow-hidden">
      <div className="flex items-center justify-between px-4 py-3 border-b border-panel-subtle bg-panel-elevated/40">
        <div className="flex items-center gap-2">
          <Icon size={14} className="text-brand" />
          <span className="text-[13px] font-semibold text-ink-primary">{title}</span>
        </div>
        {action}
      </div>
      <div className="p-4">{children}</div>
    </div>
  );
}

// ── IP row ────────────────────────────────────────────────────────────────────
function IpRow({ label, value, badge, badgeColor = 'text-ink-secondary' }) {
  return (
    <div className="flex items-center justify-between py-2 border-b border-panel-subtle last:border-0">
      <span className="text-[12px] text-ink-muted">{label}</span>
      <div className="flex items-center gap-2">
        {badge && (
          <span className={`text-[10px] px-1.5 py-0.5 rounded-full border ${badgeColor}`}>{badge}</span>
        )}
        <span className="text-[12px] font-mono font-medium text-ink-primary">{value || '—'}</span>
      </div>
    </div>
  );
}

// ── API Reference data ────────────────────────────────────────────────────────
const METHOD_STYLE = {
  GET:    'bg-ok/10 text-ok border-ok/25',
  POST:   'bg-brand/10 text-brand-light border-brand/25',
  PATCH:  'bg-warn/10 text-warn-light border-warn/25',
  PUT:    'bg-warn/10 text-warn-light border-warn/25',
  DELETE: 'bg-bad/10 text-bad-light border-bad/25',
  WS:     'bg-violet/10 text-violet-light border-violet/25',
};

const API_GROUPS = [
  {
    tag: 'Auth', prefix: '/api/auth', endpoints: [
      { method: 'POST',   path: '/token',     desc: 'Login — returns access + refresh JWT' },
      { method: 'POST',   path: '/register',  desc: 'Create new user account' },
      { method: 'GET',    path: '/me',        desc: 'Current authenticated user info' },
    ],
  },
  {
    tag: 'Users', prefix: '/api/users', endpoints: [
      { method: 'GET',    path: '/',           desc: 'List all users (admin+)' },
      { method: 'GET',    path: '/{user_id}',  desc: 'Get user details' },
      { method: 'PATCH',  path: '/{user_id}',  desc: 'Update user (role, quotas, password)' },
      { method: 'DELETE', path: '/{user_id}',  desc: 'Delete user' },
    ],
  },
  {
    tag: 'Domains', prefix: '/api/domains', endpoints: [
      { method: 'GET',    path: '/',                    desc: 'List domains (own or all for admin)' },
      { method: 'POST',   path: '/',                    desc: 'Create domain + provision DNS' },
      { method: 'PATCH',  path: '/{domain_id}',         desc: 'Update domain (PHP version, SSL, etc.)' },
      { method: 'DELETE', path: '/{domain_id}',         desc: 'Delete domain + deprovision DNS' },
      { method: 'POST',   path: '/{domain_id}/reset-dns', desc: 'Wipe and rebuild DNS zone from scratch' },
      { method: 'POST',   path: '/{domain_id}/set-master', desc: 'Set as master/panel domain (superadmin)' },
    ],
  },
  {
    tag: 'Docker / Containers', prefix: '/api/docker', endpoints: [
      { method: 'GET',    path: '/containers',                        desc: 'List all containers on webpanel_net' },
      { method: 'GET',    path: '/containers/{domain}',               desc: 'Container details' },
      { method: 'POST',   path: '/containers/{domain}/create',        desc: 'Create site container for domain' },
      { method: 'DELETE', path: '/containers/{domain}',               desc: 'Stop + remove container' },
      { method: 'POST',   path: '/containers/{domain}/action',        desc: 'start / stop / restart / pause' },
      { method: 'GET',    path: '/containers/{domain}/logs',          desc: 'Tail container logs' },
      { method: 'GET',    path: '/containers/{domain}/stats',         desc: 'CPU/memory live stats' },
      { method: 'GET',    path: '/containers/{domain}/ports',         desc: 'Port assignments' },
      { method: 'GET',    path: '/containers/{domain}/ssh-info',      desc: 'SSH connection commands' },
      { method: 'POST',   path: '/containers/{domain}/inject-panel-key', desc: 'Inject panel SSH key' },
      { method: 'POST',   path: '/containers/{domain}/webuser-ssh-key',  desc: 'Set customer SSH key' },
      { method: 'POST',   path: '/containers/{domain}/admin-ssh-key',    desc: 'Inject admin SSH key' },
      { method: 'DELETE', path: '/containers/{domain}/admin-ssh-key',    desc: 'Revoke admin SSH key' },
      { method: 'GET',    path: '/php-versions',                     desc: 'List built PHP image versions' },
      { method: 'POST',   path: '/php-versions/check-updates',       desc: 'Check for new PHP versions' },
      { method: 'POST',   path: '/php-versions/build',               desc: 'Build a specific PHP version' },
      { method: 'GET',    path: '/stats',                            desc: 'Docker daemon resource stats' },
    ],
  },
  {
    tag: 'Container Proxy', prefix: '/api/container', endpoints: [
      { method: 'GET',    path: '/{domain}/health',               desc: 'Container health check' },
      { method: 'GET',    path: '/{domain}/info',                 desc: 'Disk + service status' },
      { method: 'GET',    path: '/{domain}/services',             desc: 'List supervisord programs' },
      { method: 'POST',   path: '/{domain}/services/{program}',   desc: 'start/stop/restart service' },
      { method: 'GET',    path: '/{domain}/files',                desc: 'Browse webroot files' },
      { method: 'POST',   path: '/{domain}/exec',                 desc: 'Run whitelisted command (admin)' },
      { method: 'GET',    path: '/{domain}/backups/{area}',       desc: 'List config backups' },
      { method: 'POST',   path: '/{domain}/restore/{area}',       desc: 'Restore config snapshot (admin)' },
      { method: 'POST',   path: '/{domain}/sftp/create',          desc: 'Create/reset SFTP user' },
      { method: 'GET',    path: '/{domain}/sftp/info',            desc: 'SFTP connection info' },
      { method: 'DELETE', path: '/{domain}/sftp/revoke',          desc: 'Revoke SFTP access (admin)' },
      { method: 'POST',   path: '/{domain}/secure/ssl',           desc: 'Upload SSL cert + key (admin)' },
      { method: 'GET',    path: '/{domain}/site-backup/list',     desc: 'List full site backups' },
      { method: 'POST',   path: '/{domain}/site-backup/create',   desc: 'Create full site backup' },
      { method: 'DELETE', path: '/{domain}/site-backup/{fn}',     desc: 'Delete backup file (admin)' },
      { method: 'GET',    path: '/{domain}/site-backup/download/{fn}', desc: 'Stream backup download' },
    ],
  },
  {
    tag: 'Server / Infrastructure', prefix: '/api/server', endpoints: [
      { method: 'GET',    path: '/stats',                   desc: 'CPU, memory, disk, network stats' },
      { method: 'GET',    path: '/services',                desc: 'Docker service container states' },
      { method: 'POST',   path: '/services/{svc}/{action}', desc: 'start/stop/restart a master service' },
      { method: 'GET',    path: '/diagnostic',              desc: 'Full system diagnostic + TCP checks' },
      { method: 'WS',     path: '/ws/stats',               desc: 'Live stats stream (2s interval, auth required)' },
    ],
  },
  {
    tag: 'DNS', prefix: '/api/dns', endpoints: [
      { method: 'GET',    path: '/zones',               desc: 'List all DNS zones' },
      { method: 'GET',    path: '/zones/{zone}',        desc: 'Zone details + records' },
      { method: 'POST',   path: '/zones',               desc: 'Create DNS zone' },
      { method: 'POST',   path: '/zones/{zone}/records', desc: 'Add/replace DNS record' },
      { method: 'DELETE', path: '/zones/{zone}/records', desc: 'Delete DNS record' },
      { method: 'PATCH',  path: '/zones/{zone}/kind',   desc: 'Switch zone kind (Native/Master/Slave)' },
      { method: 'POST',   path: '/zones/{zone}/ensure', desc: 'Create zone if not exists' },
      { method: 'GET',    path: '/lookup/{domain}',     desc: 'External DNS lookup via 8.8.8.8' },
      { method: 'GET',    path: '/sync',                desc: 'Last DNS sync result' },
      { method: 'POST',   path: '/sync',                desc: 'Trigger manual DNS sync (superadmin)' },
      { method: 'GET',    path: '/ns-sync',             desc: 'NS IP sync status (superadmin)' },
      { method: 'POST',   path: '/ns-sync',             desc: 'Force NS IP sync (superadmin)' },
      { method: 'POST',   path: '/dkim/{domain}/rotate', desc: 'Rotate DKIM key for domain (superadmin)' },
    ],
  },
  {
    tag: 'Security', prefix: '/api/security', endpoints: [
      { method: 'GET',    path: '/check/{domain}',     desc: 'SSL/headers/port security scan' },
      { method: 'POST',   path: '/fix/{domain}',       desc: 'Auto-fix a security issue' },
      { method: 'GET',    path: '/threats',            desc: 'CISA Known Exploited Vulnerabilities feed' },
      { method: 'DELETE', path: '/threats/cache',      desc: 'Bust the threat intel cache' },
      { method: 'GET',    path: '/suggest/domains',    desc: 'Domains with security issues' },
      { method: 'WS',     path: '/ws/{domain}',        desc: 'Live security check stream' },
    ],
  },
  {
    tag: 'Marketplace', prefix: '/api/marketplace', endpoints: [
      { method: 'GET',    path: '/apps',                            desc: 'Full app catalogue' },
      { method: 'GET',    path: '/my-installs',                     desc: 'User installed apps' },
      { method: 'GET',    path: '/installed/{domain}',              desc: 'Apps installed on domain' },
      { method: 'POST',   path: '/install',                         desc: 'Install app to domain' },
      { method: 'GET',    path: '/install/status/{domain}/{job_id}', desc: 'Installation job status' },
      { method: 'DELETE', path: '/installed/{domain}/{app_id}',     desc: 'Remove installed app' },
      { method: 'POST',   path: '/installed/{domain}/{app_id}/repair', desc: 'Repair install' },
      { method: 'POST',   path: '/installed/{domain}/{app_id}/reset',  desc: 'Reset install' },
      { method: 'GET',    path: '/templates',                       desc: 'Site templates' },
      { method: 'POST',   path: '/templates/apply',                 desc: 'Apply template' },
      { method: 'GET',    path: '/cache',                           desc: 'App cache status' },
      { method: 'POST',   path: '/cache/refresh',                   desc: 'Refresh all cached apps' },
      { method: 'POST',   path: '/cache/refresh/{app_id}',          desc: 'Refresh one cached app' },
      { method: 'DELETE', path: '/cache/{app_id}',                  desc: 'Purge cached app' },
    ],
  },
  {
    tag: 'AI Assistant', prefix: '/api/ai', endpoints: [
      { method: 'GET',    path: '/providers',              desc: 'List configured AI providers' },
      { method: 'POST',   path: '/providers',              desc: 'Add/update AI provider key' },
      { method: 'DELETE', path: '/providers/{name}',       desc: 'Remove AI provider' },
      { method: 'POST',   path: '/start/{domain}',         desc: 'Start AI session for domain' },
      { method: 'DELETE', path: '/stop/{domain}',          desc: 'Stop AI session' },
      { method: 'WS',     path: '/ws/{domain}/{agent_id}', desc: 'AI chat WebSocket relay' },
      { method: 'GET',    path: '/admin/sessions',         desc: 'All active AI sessions (admin)' },
      { method: 'GET',    path: '/admin/settings',         desc: 'Global AI settings (admin)' },
      { method: 'PATCH',  path: '/admin/settings',         desc: 'Update AI settings (admin)' },
    ],
  },
  {
    tag: 'Notifications', prefix: '/api/notifications', endpoints: [
      { method: 'GET',    path: '/unread-count', desc: 'Unread notification count (badge)' },
      { method: 'GET',    path: '/',             desc: 'List 200 most recent notifications' },
      { method: 'POST',   path: '/{id}/read',    desc: 'Mark notification as read' },
      { method: 'POST',   path: '/read-all',     desc: 'Mark all notifications read' },
      { method: 'DELETE', path: '/{id}',         desc: 'Delete single notification' },
      { method: 'DELETE', path: '/',             desc: 'Clear all notifications' },
    ],
  },
  {
    tag: 'Logs / Terminal', prefix: '/api', endpoints: [
      { method: 'GET',    path: '/logs/sources',     desc: 'Available log sources' },
      { method: 'GET',    path: '/logs/{source}',    desc: 'Read log lines (tail + search)' },
      { method: 'GET',    path: '/logs/{source}/download', desc: 'Download log file' },
      { method: 'WS',     path: '/terminal/ws',     desc: 'PTY WebSocket terminal' },
      { method: 'GET',    path: '/log/me',           desc: 'My request audit log' },
      { method: 'DELETE', path: '/log/me',           desc: 'Clear my audit log' },
      { method: 'GET',    path: '/log/user/{id}',    desc: 'User audit log (admin)' },
    ],
  },
  {
    tag: 'Admin', prefix: '/api', endpoints: [
      { method: 'GET',    path: '/services/catalogue',           desc: 'Master service catalogue' },
      { method: 'GET',    path: '/services/{domain}',            desc: 'Per-domain service status' },
      { method: 'POST',   path: '/services/{domain}/{svc_id}',   desc: 'Install service to domain' },
      { method: 'POST',   path: '/admin/content/pin/set',        desc: 'Set content viewer PIN' },
      { method: 'POST',   path: '/admin/content/pin/verify',     desc: 'Verify PIN, get content token' },
      { method: 'GET',    path: '/admin/content/domains',        desc: 'Browse customer domains' },
      { method: 'GET',    path: '/admin/content/domains/{d}/files', desc: 'Browse domain files' },
      { method: 'GET',    path: '/admin/content/domains/{d}/read',  desc: 'Read domain file (text, ≤512KB)' },
      { method: 'GET',    path: '/localdns/hosts',               desc: 'Local DNS hosts file content' },
      { method: 'POST',   path: '/localdns/sync',                desc: 'Sync local DNS hosts from DB' },
      { method: 'GET',    path: '/localdns/setup',               desc: 'Local DNS setup instructions' },
    ],
  },
];

// ── API Reference component ───────────────────────────────────────────────────
function ApiReference() {
  const [search, setSearch]     = useState('');
  const [expanded, setExpanded] = useState(null);

  const filtered = API_GROUPS.map(g => ({
    ...g,
    endpoints: g.endpoints.filter(ep =>
      !search || ep.path.toLowerCase().includes(search.toLowerCase()) ||
      ep.desc.toLowerCase().includes(search.toLowerCase()) ||
      g.tag.toLowerCase().includes(search.toLowerCase())
    ),
  })).filter(g => g.endpoints.length > 0);

  return (
    <div className="space-y-4">
      {/* Search */}
      <div className="relative">
        <Code2 size={13} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-muted" />
        <input aria-label="Filter endpoints, paths, descriptions…"
          value={search}
          onChange={e => setSearch(e.target.value)}
          placeholder="Filter endpoints, paths, descriptions…"
          className="w-full bg-panel-elevated border border-panel-subtle rounded-xl pl-8 pr-3 py-2 text-[12px] text-ink-primary focus:outline-none focus:border-brand"
        />
        {search && (
          <button aria-label="Clear filter" onClick={() => setSearch('')} className="absolute right-3 top-1/2 -translate-y-1/2 text-ink-faint hover:text-ink-muted">
            <X size={12} />
          </button>
        )}
      </div>

      {/* Groups */}
      {filtered.map(group => (
        <div key={group.tag} className="bg-panel-card border border-panel-subtle rounded-xl overflow-hidden">
          <button
            className="w-full flex items-center justify-between px-4 py-3 text-left border-b border-panel-subtle bg-panel-elevated/40 hover:bg-panel-elevated/60 transition-colors"
            onClick={() => setExpanded(expanded === group.tag ? null : group.tag)}
          >
            <div className="flex items-center gap-2">
              <Tag size={12} className="text-brand" />
              <span className="text-[12px] font-semibold text-ink-primary">{group.tag}</span>
              <span className="text-[10px] text-ink-faint font-mono">{group.prefix}</span>
              <span className="text-[10px] bg-brand/10 text-brand px-1.5 py-0.5 rounded-full">{group.endpoints.length}</span>
            </div>
            <ChevronRight size={13} className={`text-ink-faint transition-transform ${expanded === group.tag ? 'rotate-90' : ''}`} />
          </button>

          {(expanded === group.tag || !!search) && (
            <div className="divide-y divide-panel-subtle/50">
              {group.endpoints.map((ep, i) => (
                <div
                  key={i}
                  className={`flex items-start gap-3 px-4 py-2.5 ${i % 2 === 0 ? 'bg-panel-elevated/10' : ''}`}
                >
                  <span className={`flex-shrink-0 text-[9px] font-bold px-1.5 py-0.5 rounded border mt-0.5 ${METHOD_STYLE[ep.method] ?? METHOD_STYLE.GET}`}>
                    {ep.method}
                  </span>
                  <div className="flex-1 min-w-0">
                    <code className="text-[12px] font-mono text-ink-secondary">
                      {group.prefix}{ep.path}
                    </code>
                    <p className="text-[11px] text-ink-faint mt-0.5">{ep.desc}</p>
                  </div>
                  {ep.method === 'WS' && (
                    <Lock size={11} className="text-ink-faint flex-shrink-0 mt-1" title="Requires auth token" />
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      ))}

      {filtered.length === 0 && (
        <div className="flex flex-col items-center py-12 text-ink-muted gap-2">
          <Code2 size={24} />
          <span className="text-[13px]">No endpoints match "{search}"</span>
        </div>
      )}
    </div>
  );
}

// ── Domain selector (for Domain Rules tab) ────────────────────────────────────
function DomainRulesTab() {
  const [domains,     setDomains]     = useState([]);
  const [selected,    setSelected]    = useState(null);
  const [loadingList, setLoadingList] = useState(true);
  const [failed,      setFailed]      = useState(false);

  useEffect(() => {
    (async () => {
      try {
        const { data } = await api.get('/api/domains/');
        setDomains(Array.isArray(data) ? data : data.domains ?? []);
      } catch {
        setFailed(true);
      } finally {
        setLoadingList(false);
      }
    })();
  }, []);

  if (loadingList) return (
    <div className="flex items-center justify-center py-12">
      <div className="w-5 h-5 border-2 border-brand border-t-transparent rounded-full animate-spin" />
    </div>
  );

  return (
    <div className="space-y-4">
      {/* Domain picker */}
      <div className="bg-panel-card border border-panel-subtle rounded-2xl p-4">
        <p className="text-[12px] text-ink-muted mb-3">
          Select a domain to manage its IP and country access rules.
          Rules apply at the Traefik layer — your master server IPs are always whitelisted.
        </p>
        <div className="flex flex-wrap gap-2">
          {domains.length === 0 && (
            <span className="text-[12px] text-ink-faint">{failed ? 'Could not load the domains. Refresh the page to try again.' : 'No domains found'}</span>
          )}
          {domains.map(d => (
            <button
              key={d.id}
              onClick={() => setSelected(d)}
              className={`px-3 py-1.5 rounded-lg text-[12px] font-medium border transition-colors ${
                selected?.id === d.id
                  ? 'bg-brand/15 text-brand border-brand/30'
                  : 'bg-panel-elevated text-ink-secondary border-panel-subtle hover:border-brand/30'
              }`}
            >
              {d.name}
            </button>
          ))}
        </div>
      </div>

      {selected && (
        <div>
          <div className="flex items-center gap-2 mb-3">
            <ShieldOff size={14} className="text-brand" />
            <span className="text-[13px] font-semibold text-ink-primary">
              Access Rules — <span className="text-brand font-mono">{selected.name}</span>
            </span>
          </div>
          <DomainAccessRules domainId={selected.id} />
        </div>
      )}
    </div>
  );
}

// ── Page ──────────────────────────────────────────────────────────────────────
export default function NetworkingPage() {
  const [tab,          setTab]          = useState('overview');
  const [netInfo,      setNetInfo]      = useState(null);
  const [loading,      setLoading]      = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const { data } = await api.get('/api/server/stats');
      setNetInfo(data);
    } catch {
      toast.error('Failed to load network info');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const external = netInfo?.external_ip ?? '—';
  const internals = netInfo?.internal_ips ?? [];
  const netIf = netInfo?.net_interfaces ?? {};

  return (
    <div className="max-w-5xl mx-auto space-y-5">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="w-9 h-9 rounded-xl bg-brand/15 flex items-center justify-center">
            <Network size={18} className="text-brand" />
          </div>
          <div>
            <h1 className="text-[17px] font-bold text-ink-primary">Networking</h1>
            <p className="text-[11px] text-ink-muted">IP info · Domain rules · API Reference</p>
          </div>
        </div>
        <button
          onClick={load}
          className="p-2 rounded-lg text-ink-muted hover:text-ink-primary hover:bg-panel-elevated transition-colors"
          title="Refresh"
        >
          <RefreshCw size={14} />
        </button>
      </div>

      {/* Tab bar */}
      <div className="flex gap-1 bg-panel-elevated/40 rounded-xl p-1 w-fit border border-panel-subtle">
        {TABS.map(t => (
          <button
            key={t.id}
            onClick={() => setTab(t.id)}
            className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] font-medium transition-colors ${
              tab === t.id
                ? 'bg-panel-card text-ink-primary shadow-sm border border-panel-subtle'
                : 'text-ink-muted hover:text-ink-secondary'
            }`}
          >
            <t.icon size={12} />
            {t.label}
          </button>
        ))}
      </div>

      {/* Overview tab */}
      {tab === 'overview' && (
        <>
          {loading ? (
            <div className="flex items-center justify-center py-20">
              <div className="w-6 h-6 border-2 border-brand border-t-transparent rounded-full animate-spin" />
            </div>
          ) : (
            <>
              {/* IP Info */}
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                <Card icon={Globe} title="IP Addresses">
                  <IpRow
                    label="External / Public IP"
                    value={external}
                    badge="Public"
                    badgeColor="bg-ok/10 text-ok border-ok/25"
                  />
                  {internals.map(ip => (
                    <IpRow key={ip} label="Internal" value={ip}
                      badge="LAN" badgeColor="bg-brand/10 text-brand border-brand/25" />
                  ))}
                </Card>

                <Card icon={Wifi} title="Network Interfaces">
                  {Object.entries(netIf).length > 0 ? (
                    <div className="space-y-3">
                      {Object.entries(netIf).map(([iface, n]) => (
                        <div key={iface} className="rounded-xl border border-panel-border bg-panel-elevated/40 overflow-hidden">
                          {/* Interface header */}
                          <div className="flex items-center justify-between px-3 py-2 bg-panel-elevated/60 border-b border-panel-border">
                            <div className="flex items-center gap-2">
                              <span className={`w-2 h-2 rounded-full ${n.is_up ? 'bg-ok' : 'bg-bad'}`} />
                              <span className="text-[13px] font-mono font-semibold text-ink-primary">{iface}</span>
                              {n.driver && (
                                <span className="text-[10px] px-1.5 py-0.5 rounded bg-panel-subtle border border-panel-border text-ink-muted font-mono">
                                  {n.driver}
                                </span>
                              )}
                            </div>
                            <div className="flex items-center gap-3 text-[11px] text-ink-muted">
                              {n.speed_mbps > 0 && (
                                <span className="text-ink-faint">{n.speed_mbps} Mbps</span>
                              )}
                              <span className="flex items-center gap-0.5"><ArrowUp size={10} className="text-ok" />{n.sent_mb} MB</span>
                              <span className="flex items-center gap-0.5"><ArrowDown size={10} className="text-brand" />{n.recv_mb} MB</span>
                            </div>
                          </div>
                          {/* Interface details grid */}
                          <div className="grid grid-cols-2 md:grid-cols-3 gap-x-4 gap-y-1.5 px-3 py-2.5">
                            {n.ip && (
                              <div>
                                <p className="text-[9px] uppercase tracking-wide text-ink-faint">IP Address</p>
                                <p className="text-[12px] font-mono text-ink-primary">{n.ip}</p>
                              </div>
                            )}
                            {n.mask && (
                              <div>
                                <p className="text-[9px] uppercase tracking-wide text-ink-faint">Subnet Mask</p>
                                <p className="text-[12px] font-mono text-ink-secondary">{n.mask}</p>
                              </div>
                            )}
                            {n.gateway && (
                              <div>
                                <p className="text-[9px] uppercase tracking-wide text-ink-faint">Gateway</p>
                                <p className="text-[12px] font-mono text-ink-secondary">{n.gateway}</p>
                              </div>
                            )}
                            {n.mac && (
                              <div>
                                <p className="text-[9px] uppercase tracking-wide text-ink-faint">MAC Address</p>
                                <p className="text-[12px] font-mono text-ink-secondary">{n.mac}</p>
                              </div>
                            )}
                            {n.manufacturer && (
                              <div>
                                <p className="text-[9px] uppercase tracking-wide text-ink-faint">Manufacturer</p>
                                <p className="text-[12px] text-ink-secondary">{n.manufacturer}</p>
                              </div>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div className="flex flex-col items-center py-6 gap-2 text-ink-muted">
                      <Wifi size={20} />
                      <span className="text-[12px]">No interface data available</span>
                    </div>
                  )}
                </Card>
              </div>

              <p className="flex items-center gap-2 text-[12px] text-ink-muted">
                <Shield size={14} className="text-brand" />
                Blocked addresses and jails are on the <Link to="/security" className="text-brand hover:underline">Security page</Link>.
              </p>
            </>
          )}
        </>
      )}

      {/* Domain Rules tab */}
      {tab === 'domain-acl' && <DomainRulesTab />}

      {/* API Reference tab */}
      {tab === 'api' && <ApiReference />}
    </div>
  );
}
