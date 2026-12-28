import { useState, useEffect, useCallback } from 'react';
import api from '../utils/api';
import { toastSuccess, toastError } from '../utils/toast';
import {
  Globe, Plus, Trash2, RefreshCw, AlertTriangle, Loader,
  ShieldCheck, Search, Server, ArrowLeftRight, Hash,
  CheckCircle, XCircle, ExternalLink,
} from 'lucide-react';

const DNS_PORTS = [
  { port: 53,  proto: 'UDP', desc: 'DNS queries' },
  { port: 53,  proto: 'TCP', desc: 'DNS zone transfers / large responses' },
];

function StatusPill({ state }) {
  const map = {
    active:         { cls: 'bg-ok/15 text-ok-light border-ok/25',      dot: 'bg-ok',      label: 'Up' },
    inactive:       { cls: 'bg-bad/15 text-bad-light border-bad/25',    dot: 'bg-bad',     label: 'Down' },
    failed:         { cls: 'bg-bad/15 text-bad-light border-bad/25',    dot: 'bg-bad',     label: 'Failed' },
    restarting:     { cls: 'bg-warn/15 text-warn-light border-warn/25', dot: 'bg-warn',    label: 'Restarting' },
    'not installed':{ cls: 'bg-panel-elevated text-ink-muted border-panel-border', dot: 'bg-ink-muted', label: 'Not installed' },
  };
  const s = map[state] ?? { cls: 'bg-panel-elevated text-ink-muted border-panel-border', dot: 'bg-ink-muted', label: state || '…' };
  return (
    <span className={`inline-flex items-center gap-1.5 text-[11px] font-semibold px-2.5 py-1 rounded-full border ${s.cls}`}>
      <span className={`w-1.5 h-1.5 rounded-full ${s.dot}`} />
      {s.label}
    </span>
  );
}

function PortPill({ port, proto }) {
  return (
    <span className="inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded-md bg-brand/10 text-brand-light border border-brand/20">
      :{port} {proto}
    </span>
  );
}

const ROLE_STYLES = {
  'Nameserver':  'bg-blue-500/15 text-blue-300 border-blue-500/25',
  'Mail':        'bg-amber-500/15 text-amber-300 border-amber-500/25',
  'SPF':         'bg-emerald-500/15 text-emerald-300 border-emerald-500/25',
  'DKIM':        'bg-teal-500/15 text-teal-300 border-teal-500/25',
  'DMARC':       'bg-cyan-500/15 text-cyan-300 border-cyan-500/25',
  'Security':    'bg-rose-500/15 text-rose-300 border-rose-500/25',
  'IPv4':        'bg-green-500/15 text-green-300 border-green-500/25',
  'IPv6':        'bg-indigo-500/15 text-indigo-300 border-indigo-500/25',
  'Alias':       'bg-purple-500/15 text-purple-300 border-purple-500/25',
  'Service':     'bg-orange-500/15 text-orange-300 border-orange-500/25',
  'Text':        'bg-slate-500/15 text-slate-300 border-slate-500/25',
  'Authority':   'bg-pink-500/15 text-pink-300 border-pink-500/25',
  'Subdomain':   'bg-violet-500/15 text-violet-300 border-violet-500/25',
  'Apex':        'bg-sky-500/15 text-sky-300 border-sky-500/25',
};

function classifyRecord(type, name, content, zone) {
  const apex = (zone || '').replace(/\.$/, '');
  const n    = (name || '').replace(/\.$/, '');
  const c    = (content || '').toLowerCase();
  const isSub = apex && n !== apex && n !== '@' && n !== '' && n.endsWith(`.${apex}`);

  if (type === 'NS')   return 'Nameserver';
  if (type === 'SOA')  return 'Authority';
  if (type === 'MX')   return 'Mail';
  if (type === 'AAAA') return isSub ? 'Subdomain' : 'IPv6';
  if (type === 'A')    return isSub ? 'Subdomain' : 'Apex';
  if (type === 'CNAME') return 'Alias';
  if (type === 'SRV')  return 'Service';
  if (type === 'CAA')  return 'Security';
  if (type === 'TXT') {
    if (c.startsWith('v=spf1'))  return 'SPF';
    if (c.includes('v=dkim1'))   return 'DKIM';
    if (n.startsWith('_dmarc'))  return 'DMARC';
    return 'Text';
  }
  return isSub ? 'Subdomain' : 'Text';
}

function RolePill({ role }) {
  const cls = ROLE_STYLES[role] || ROLE_STYLES['Text'];
  return (
    <span className={`inline-flex items-center text-[10px] font-semibold px-1.5 py-0.5 rounded-full border select-none whitespace-nowrap ${cls}`}>
      {role}
    </span>
  );
}

const DNS_PROVIDERS = [
  { pattern: /\.cloudflare\.com$/i,     name: 'Cloudflare',         url: 'https://www.cloudflare.com/dns/' },
  { pattern: /\.ns\.cloudflare\.com$/i, name: 'Cloudflare',         url: 'https://www.cloudflare.com/dns/' },
  { pattern: /awsdns/i,                 name: 'Amazon Route 53',    url: 'https://aws.amazon.com/route53/' },
  { pattern: /\.googledomains\.com$/i,  name: 'Google Domains DNS', url: 'https://domains.google/' },
  { pattern: /dns\.google$/i,           name: 'Google Public DNS',  url: 'https://developers.google.com/speed/public-dns' },
  { pattern: /\.akam\.net$/i,           name: 'Akamai',             url: 'https://www.akamai.com/solutions/security/dns' },
  { pattern: /\.ultradns\./i,           name: 'UltraDNS',           url: 'https://vercara.com/ultradns' },
  { pattern: /\.dynect\.net$/i,         name: 'Dyn DNS',            url: 'https://help.dyn.com/' },
  { pattern: /\.registrar-servers\.com$/i, name: 'Namecheap',       url: 'https://www.namecheap.com/' },
  { pattern: /\.domaincontrol\.com$/i,  name: 'GoDaddy',            url: 'https://www.godaddy.com/' },
  { pattern: /\.name-services\.com$/i,  name: 'enom / Tucows',      url: 'https://www.enom.com/' },
  { pattern: /\.digitalocean\.com$/i,   name: 'DigitalOcean DNS',   url: 'https://www.digitalocean.com/products/dns' },
  { pattern: /\.linode\.com$/i,         name: 'Linode / Akamai',    url: 'https://www.linode.com/docs/products/networking/dns-manager/' },
  { pattern: /\.hetzner\.com$/i,        name: 'Hetzner DNS',        url: 'https://www.hetzner.com/dns-console' },
  { pattern: /\.ovh\.net$/i,            name: 'OVH',                url: 'https://www.ovhcloud.com/en/domains/dns-anycast/' },
  { pattern: /\.vultr\.com$/i,          name: 'Vultr DNS',          url: 'https://www.vultr.com/docs/introduction-to-vultr-dns/' },
];

function detectDnsProvider(nsRecords) {
  if (!nsRecords?.length) return null;
  for (const ns of nsRecords) {
    for (const p of DNS_PROVIDERS) {
      if (p.pattern.test(ns)) return p;
    }
  }
  // Generic: extract domain from first NS
  try {
    const parts = nsRecords[0].split('.');
    if (parts.length >= 2) {
      const apex = parts.slice(-2).join('.');
      return { name: apex, url: null };
    }
  } catch {}
  return null;
}

function parseSoa(content) {
  if (!content) return null;
  const p = content.split(/\s+/);
  if (p.length < 7) return null;
  return {
    primary_ns: p[0].replace(/\.$/, ''),
    email:      p[1].replace(/\.$/, '').replace(/^(\S+?)\./, '$1@'),
    serial:     p[2],
    refresh:    p[3],
    retry:      p[4],
    expire:     p[5],
    minimum:    p[6],
  };
}

function SoaPanel({ zone, rrsets, onRefresh }) {
  const soaRr  = rrsets?.find(r => r.type === 'SOA');
  const soaRaw = soaRr?.records?.[0]?.content || '';
  const soa    = parseSoa(soaRaw);

  const [editing,  setEditing]  = useState(false);
  const [bumping,  setBumping]  = useState(false);
  const [form,     setForm]     = useState({});

  useEffect(() => {
    if (soa) setForm({ ...soa });
  // eslint-disable-next-line react-hooks/exhaustive-deps -- soa is parsed from soaRaw
  }, [soaRaw]);

  if (!soa) return null;

  const bump = async () => {
    if (!zone) return;
    setBumping(true);
    try {
      const { data } = await api.patch(`/api/dns/zones/${zone}/soa`, { serial: 0 });
      toastSuccess(`Serial bumped → ${data.serial}`);
      onRefresh();
    } catch (e) {
      toastError(e?.response?.data?.detail || 'Failed to bump serial');
    } finally {
      setBumping(false);
    }
  };

  const save = async () => {
    if (!zone) return;
    setBumping(true);
    try {
      // Convert email back to DNS format: user@domain → user.domain.
      const emailDns = form.email.includes('@')
        ? form.email.replace('@', '.') + '.'
        : form.email;
      await api.patch(`/api/dns/zones/${zone}/soa`, {
        primary_ns: form.primary_ns,
        email:      emailDns,
        serial:     parseInt(form.serial) || 0,
        refresh:    parseInt(form.refresh),
        retry:      parseInt(form.retry),
        expire:     parseInt(form.expire),
        minimum:    parseInt(form.minimum),
      });
      toastSuccess('SOA record updated');
      setEditing(false);
      onRefresh();
    } catch (e) {
      toastError(e?.response?.data?.detail || 'Failed to update SOA');
    } finally {
      setBumping(false);
    }
  };

  const f = (label, key, mono = false) => (
    <div>
      <label htmlFor={`soa-${key}`} className="block text-[10px] text-ink-faint uppercase tracking-wide mb-1">{label}</label>
      <input
        id={`soa-${key}`}
        className={`input w-full text-xs ${mono ? 'font-mono' : ''}`}
        value={form[key] || ''}
        onChange={e => setForm(x => ({ ...x, [key]: e.target.value }))}
      />
    </div>
  );

  return (
    <div className="panel p-4 space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-[13px] font-semibold text-ink-primary flex items-center gap-2">
          <Hash size={14} className="text-brand" /> SOA Record
          <span className="text-[11px] font-normal text-ink-muted">(Start of Authority)</span>
        </h2>
        <div className="flex items-center gap-2">
          <button
            onClick={bump}
            disabled={bumping}
            className="btn-ghost text-xs py-1 px-2.5 flex items-center gap-1 disabled:opacity-50"
            title="Increment serial by 1"
          >
            {bumping ? <Loader size={11} className="animate-spin" /> : <RefreshCw size={11} />}
            Bump Serial
          </button>
          <button
            onClick={() => setEditing(e => !e)}
            className="btn-ghost text-xs py-1 px-2.5"
          >
            {editing ? 'Cancel' : 'Edit'}
          </button>
        </div>
      </div>

      {!editing ? (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          {[
            { label: 'Serial',      val: soa.serial,     highlight: true },
            { label: 'Primary NS',  val: soa.primary_ns, mono: true },
            { label: 'Hostmaster',  val: soa.email },
            { label: 'Refresh',     val: `${soa.refresh}s` },
            { label: 'Retry',       val: `${soa.retry}s` },
            { label: 'Expire',      val: `${soa.expire}s` },
            { label: 'Min TTL',     val: `${soa.minimum}s` },
          ].map(({ label, val, highlight, mono }) => (
            <div key={label} className={`rounded-lg p-2.5 ${highlight ? 'bg-brand/10 border border-brand/25' : 'bg-panel-elevated'}`}>
              <p className="text-[10px] text-ink-faint uppercase tracking-wide">{label}</p>
              <p className={`text-sm mt-0.5 ${highlight ? 'text-brand-light font-bold font-mono' : mono ? 'font-mono text-ink-primary text-xs' : 'text-ink-primary'}`}>
                {val}
              </p>
            </div>
          ))}
        </div>
      ) : (
        <div className="space-y-3">
          <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
            {f('Primary NS', 'primary_ns', true)}
            {f('Hostmaster Email', 'email')}
            {f('Serial', 'serial', true)}
            {f('Refresh (s)', 'refresh', true)}
            {f('Retry (s)', 'retry', true)}
            {f('Expire (s)', 'expire', true)}
            {f('Min TTL (s)', 'minimum', true)}
          </div>
          <button onClick={save} disabled={bumping} className="btn-primary text-xs px-3 py-1.5 disabled:opacity-50">
            {bumping ? 'Saving…' : 'Save SOA'}
          </button>
        </div>
      )}
    </div>
  );
}

export default function DnsPage() {
  const [domains,   setDomains]   = useState([]);
  const [selected,  setSelected]  = useState('');
  const [records,   setRecords]   = useState([]);
  const [rawRrsets, setRawRrsets] = useState([]);
  const [dnsState,  setDnsState]  = useState(null);
  const [loading,   setLoading]   = useState(false);
  const [ensuring,  setEnsuring]  = useState(false);
  const [form, setForm] = useState({ type: 'A', name: '', content: '', ttl: 300 });
  const [editRecord, setEditRecord] = useState(null);   // { origName, origType, type, name, content, ttl }
  const [editSaving, setEditSaving] = useState(false);
  const [pollMinutes, setPollMinutes] = useState(3);

  // External DNS lookup state
  const [extLookup, setExtLookup] = useState(null);
  const [extLoading, setExtLoading] = useState(false);

  // DNS mode switching state
  const [zoneKind, setZoneKind] = useState(null);   // 'Native' | 'Master' | 'Slave'
  const [switching, setSwitching] = useState(false);

  const DNS_TYPES = ['A', 'AAAA', 'CNAME', 'MX', 'TXT', 'NS', 'SRV', 'CAA'];

  useEffect(() => {
    api.get('/api/domains/').then(r => {
      const list = r.data?.domains || r.data || [];
      setDomains(list);
      if (list.length) setSelected(list[0].name || list[0]);
    }).catch(() => {});

    api.get('/api/server/services').then(r => {
      setDnsState(r.data?.powerdns ?? 'unknown');
    }).catch(() => setDnsState('unknown'));

    api.get('/api/dns/poll-interval').then(r => {
      const secs = r.data?.interval_seconds || 180;
      setPollMinutes(Math.ceil(secs / 60));
    }).catch(() => {});
  }, []);

  // Flatten PowerDNS rrsets into display rows
  const parseRrsets = (rrsets) => {
    const rows = [];
    for (const rrset of (rrsets || [])) {
      const name = (rrset.name || '').replace(/\.$/, '');
      for (const rec of (rrset.records || [])) {
        if (!rec.disabled) {
          rows.push({ type: rrset.type, name, content: rec.content, ttl: rrset.ttl });
        }
      }
    }
    return rows;
  };

  const loadRecords = useCallback(async (zone) => {
    const z = zone || selected;
    if (!z) return;
    setLoading(true);
    try {
      const { data } = await api.get(`/api/dns/zones/${z}`);
      const rrsets = data?.rrsets || data?.records || [];
      setRawRrsets(rrsets);
      setRecords(parseRrsets(rrsets));
      // Normalise legacy Master/Slave names from older PowerDNS responses
      const kindMap = { Master: 'Primary', Slave: 'Secondary' };
      const rawKind = data?.kind || null;
      setZoneKind(kindMap[rawKind] ?? rawKind);
    } catch (e) {
      toastError(e?.response?.data?.detail || 'Failed to load DNS records');
      setRecords([]);
      setZoneKind(null);
    } finally {
      setLoading(false);
    }
  }, [selected]);

  // Auto-load records when selected domain changes
  useEffect(() => {
    if (selected) {
      loadRecords(selected);
      loadExternal(selected);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps -- both load the zone passed in
  }, [selected]);

  const loadExternal = async (zone) => {
    const z = zone || selected;
    if (!z) return;
    setExtLoading(true);
    try {
      const { data } = await api.get(`/api/dns/lookup/${encodeURIComponent(z)}`);
      setExtLookup(data);
    } catch {
      setExtLookup(null);
    } finally {
      setExtLoading(false);
    }
  };

  const handleEnsureZone = async () => {
    if (!selected) return;
    setEnsuring(true);
    try {
      await api.post(`/api/dns/zones/${encodeURIComponent(selected)}/ensure`);
      toastSuccess(`Zone ${selected} ensured in PowerDNS`);
      await loadRecords(selected);
    } catch (e) {
      toastError(e?.response?.data?.detail || 'Failed to create zone');
    } finally {
      setEnsuring(false);
    }
  };

  const handleSwitchKind = async (newKind) => {
    if (!selected || switching) return;
    setSwitching(true);
    try {
      await api.patch(`/api/dns/zones/${encodeURIComponent(selected)}/kind`, { kind: newKind });
      toastSuccess(`Zone switched to ${newKind}`);
      setZoneKind(newKind);
    } catch (e) {
      toastError(e?.response?.data?.detail || 'Failed to switch zone kind');
    } finally {
      setSwitching(false);
    }
  };

  const handleAddRecord = async () => {
    if (!selected || !form.name || !form.content) return;
    try {
      await api.post(`/api/dns/zones/${selected}/records`, {
        name: form.name,
        type: form.type,
        content: form.content,
        ttl: form.ttl,
      });
      toastSuccess('DNS record added');
      setForm({ type: 'A', name: '', content: '', ttl: 300 });
      await loadRecords(selected);
    } catch (e) {
      toastError(e?.response?.data?.detail || 'Failed to add record');
    }
  };

  const handleDeleteRecord = async (name, type) => {
    if (!selected) return;
    try {
      await api.delete(`/api/dns/zones/${selected}/records?name=${encodeURIComponent(name)}&type=${encodeURIComponent(type)}`);
      toastSuccess('Record deleted');
      await loadRecords(selected);
    } catch (e) {
      toastError(e?.response?.data?.detail || 'Failed to delete record');
    }
  };

  const handleEditSave = async () => {
    if (!editRecord || !selected) return;
    setEditSaving(true);
    try {
      const nameChanged = editRecord.name !== editRecord.origName;
      const typeChanged = editRecord.type !== editRecord.origType;
      // If name or type changed, remove the old rrset first
      if (nameChanged || typeChanged) {
        await api.delete(
          `/api/dns/zones/${selected}/records?name=${encodeURIComponent(editRecord.origName)}&type=${encodeURIComponent(editRecord.origType)}`
        );
      }
      await api.post(`/api/dns/zones/${selected}/records`, {
        name:    editRecord.name,
        type:    editRecord.type,
        content: editRecord.content,
        ttl:     editRecord.ttl,
      });
      toastSuccess(`DNS edit applied — will be published in ~${pollMinutes} min`);
      setEditRecord(null);
      await loadRecords(selected);
    } catch (e) {
      toastError(e?.response?.data?.detail || 'Failed to update record');
    } finally {
      setEditSaving(false);
    }
  };


  return (
    <div className="space-y-5">

      {/* Header */}
      <div>
        <h1 className="text-[20px] font-bold text-ink-primary flex items-center gap-2">
          <Globe size={20} className="text-brand" /> DNS Manager
        </h1>
        <p className="text-[13px] text-ink-muted mt-0.5">
          DNS is managed by the PowerDNS master container.
        </p>
      </div>

      {/* Status banner */}
      <div className="panel p-4 flex flex-wrap items-center gap-4">
        <div className="flex items-center gap-3">
          <span className="text-[13px] font-semibold text-ink-primary">PowerDNS</span>
          <StatusPill state={dnsState} />
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-[11px] text-ink-muted">Serving on:</span>
          {DNS_PORTS.map(p => (
            <PortPill key={`${p.port}-${p.proto}`} port={p.port} proto={p.proto} />
          ))}
        </div>
        {dnsState && dnsState !== 'active' && dnsState !== null && (
          <div className="flex items-center gap-1.5 text-[12px] text-warn-light ml-auto">
            <AlertTriangle size={13} /> PowerDNS is not running — DNS will not resolve.
          </div>
        )}
      </div>

      {/* Domain selector */}
      <div className="flex gap-3 flex-wrap items-center">
        <select aria-label="Domain"
          className="input w-56"
          value={selected}
          onChange={e => { setSelected(e.target.value); setRecords([]); setRawRrsets([]); setExtLookup(null); setZoneKind(null); }}
        >
          {domains.length === 0 && <option value="">No domains</option>}
          {domains.map(d => {
            const name = d.name || d;
            return <option key={name} value={name}>{name}</option>;
          })}
        </select>
        <button
          onClick={() => { loadRecords(selected); loadExternal(selected); }}
          disabled={loading || !selected}
          className="btn-ghost flex items-center gap-1.5 text-sm py-1.5 px-3 disabled:opacity-50"
        >
          {loading ? <Loader size={14} className="animate-spin" /> : <RefreshCw size={14} />}
          Refresh
        </button>
        <button
          onClick={handleEnsureZone}
          disabled={ensuring || !selected}
          className="btn-ghost flex items-center gap-1.5 text-sm py-1.5 px-3 disabled:opacity-50 text-brand-light"
        >
          {ensuring ? <Loader size={14} className="animate-spin" /> : <ShieldCheck size={14} />}
          Create Zone
        </button>

        {/* Master / Slave toggle */}
        {zoneKind && (
          <div className="flex items-center gap-2 ml-auto">
            <span className="text-[11px] text-ink-muted flex items-center gap-1">
              <ArrowLeftRight size={11} /> Zone mode:
            </span>
            {['Native', 'Primary', 'Secondary'].map(k => (
              <button
                key={k}
                onClick={() => handleSwitchKind(k)}
                disabled={switching || zoneKind === k}
                className={`text-[11px] px-2.5 py-1 rounded-full border font-semibold transition-colors ${
                  zoneKind === k
                    ? 'bg-brand/15 text-brand-light border-brand/30'
                    : 'bg-panel-elevated text-ink-muted border-panel-border hover:border-brand/40 hover:text-brand-light'
                } disabled:opacity-60`}
              >
                {k}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Delegation / AAAA warnings */}
      {extLookup && selected && (() => {
        const srv          = extLookup.server_ip;
        const nsIps        = Object.values(extLookup.ns_ips || {}).flat();
        const delegated    = srv && nsIps.length > 0 && nsIps.some(ip => ip === srv);
        const aPointsHere  = srv && (extLookup.A || []).includes(srv);
        const hasAAAA      = (extLookup.AAAA || []).length > 0;
        if (delegated && aPointsHere && !hasAAAA) return null;
        return (
          <div className="space-y-1.5">
            {!delegated && (
              <div className="flex items-center gap-2.5 rounded-lg px-3 py-2.5 border bg-warn/10 border-warn/25 text-warn-light text-[12px]">
                <AlertTriangle size={14} className="shrink-0" />
                <span className="font-semibold">Not delegated to this server</span>
                {srv && nsIps.length > 0 && (
                  <span className="text-ink-muted font-normal">— NS resolves to <span className="font-mono">{nsIps[0]}</span>, expected <span className="font-mono">{srv}</span>. Update glue records at your registrar.</span>
                )}
              </div>
            )}
            {!aPointsHere && srv && (extLookup.A || []).length > 0 && (
              <div className="flex items-center gap-2.5 rounded-lg px-3 py-2.5 border bg-bad/10 border-bad/25 text-bad-light text-[12px]">
                <XCircle size={14} className="shrink-0" />
                <span className="font-semibold">A record points elsewhere</span>
                <span className="text-ink-muted font-normal">— currently <span className="font-mono">{extLookup.A[0]}</span>, expected <span className="font-mono">{srv}</span></span>
              </div>
            )}
            {hasAAAA && (
              <div className="flex items-start gap-2.5 rounded-lg px-3 py-2.5 border bg-bad/10 border-bad/25 text-bad-light text-[12px]">
                <XCircle size={14} className="shrink-0 mt-0.5" />
                <div>
                  <span className="font-semibold">AAAA (IPv6) records exist — breaks Let's Encrypt</span>
                  <span className="text-ink-muted font-normal ml-1">Remove at your DNS provider if this server has no IPv6.</span>
                  <div className="flex flex-wrap gap-1 mt-1">
                    {extLookup.AAAA.map((v, i) => (
                      <span key={i} className="font-mono text-[11px] bg-bad/15 px-1.5 py-0.5 rounded">{v}</span>
                    ))}
                  </div>
                </div>
              </div>
            )}
          </div>
        );
      })()}

      {/* SOA panel */}
      {rawRrsets.length > 0 && (
        <SoaPanel zone={selected} rrsets={rawRrsets} onRefresh={() => loadRecords(selected)} />
      )}

      {/* Add record form */}
      <div className="panel p-4">
        <h2 className="text-[13px] font-semibold text-ink-primary mb-3">Add DNS Record</h2>
        <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
          <select aria-label="Record type" className="input" value={form.type} onChange={e => setForm(f => ({ ...f, type: e.target.value }))}>
            {DNS_TYPES.map(t => <option key={t}>{t}</option>)}
          </select>
          <input aria-label="Name (@ for root)" className="input" placeholder="Name (@ for root)" value={form.name}
            onChange={e => setForm(f => ({ ...f, name: e.target.value }))} />
          <input aria-label="Content / Value" className="input md:col-span-2" placeholder="Content / Value" value={form.content}
            onChange={e => setForm(f => ({ ...f, content: e.target.value }))} />
          <input aria-label="TTL" className="input" type="number" placeholder="TTL" value={form.ttl}
            onChange={e => setForm(f => ({ ...f, ttl: parseInt(e.target.value) || 300 }))} />
        </div>
        <button
          onClick={handleAddRecord}
          disabled={!selected || !form.name || !form.content}
          className="btn-primary mt-3 flex items-center gap-1.5 text-sm disabled:opacity-50"
        >
          <Plus size={14} /> Add Record
        </button>
      </div>

      {/* Records table */}
      <div className="panel overflow-hidden">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-panel-border">
              {['Type', 'Role', 'Name', 'Content', 'TTL', 'Actions'].map(h => (
                <th key={h} className="tbl-head">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan={6} className="text-center py-10 text-ink-muted text-sm">
                  <Loader size={16} className="animate-spin inline mr-2" />Loading records…
                </td>
              </tr>
            ) : records.length === 0 ? (
              <tr>
                <td colSpan={6} className="text-center py-10 text-ink-muted text-sm">
                  {selected ? 'No records found.' : 'Select a domain to view DNS records.'}
                </td>
              </tr>
            ) : records.map((r, i) => {
              const role = classifyRecord(r.type, r.name, r.content, selected);
              return (
                <tr key={i} className="border-b border-panel-border/50 hover:bg-panel-elevated transition-colors">
                  <td className="tbl-cell">
                    <span className="font-mono text-xs bg-panel-elevated px-1.5 py-0.5 rounded">{r.type}</span>
                  </td>
                  <td className="tbl-cell">
                    <RolePill role={role} />
                  </td>
                  <td className="tbl-cell font-mono text-xs text-ink-secondary">{r.name}</td>
                  <td
                    className="tbl-cell font-mono text-xs text-ink-muted max-w-xs truncate cursor-pointer select-none hover:text-ink-primary hover:bg-brand/5 rounded transition-colors"
                    title="Double-click to edit"
                    onDoubleClick={() => setEditRecord({
                      origName: r.name, origType: r.type,
                      type: r.type, name: r.name, content: r.content, ttl: r.ttl,
                    })}
                  >{r.content}</td>
                  <td className="tbl-cell text-ink-muted text-xs">{r.ttl}</td>
                  <td className="tbl-cell">
                    <button
                      onClick={() => handleDeleteRecord(r.name, r.type)}
                      className="text-ink-muted hover:text-bad-light transition-colors p-1"
                      title="Delete record"
                    >
                      <Trash2 size={13} />
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Inline record edit modal */}
      {editRecord && (
        <div className="fixed inset-0 bg-black/60 z-50 flex items-center justify-center p-4" onClick={() => setEditRecord(null)}>
          <div className="bg-panel-800 border border-panel-600 rounded-xl w-full max-w-lg shadow-2xl" onClick={e => e.stopPropagation()}>
            <div className="px-5 py-4 border-b border-panel-600">
              <h3 className="text-[14px] font-semibold text-ink-primary flex items-center gap-2">
                <span className="font-mono text-xs bg-panel-elevated px-2 py-0.5 rounded text-brand-light">{editRecord.origType}</span>
                Edit DNS Record
              </h3>
              <p className="text-[11px] text-ink-muted mt-0.5">Zone: <span className="font-mono">{selected}</span></p>
            </div>
            <div className="px-5 py-4 space-y-3">
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label htmlFor="dns-type" className="block text-[10px] text-ink-faint uppercase tracking-wide mb-1">Type</label>
                  <select id="dns-type"
                    className="input w-full text-xs"
                    value={editRecord.type}
                    onChange={e => setEditRecord(r => ({ ...r, type: e.target.value }))}
                  >
                    {DNS_TYPES.map(t => <option key={t}>{t}</option>)}
                  </select>
                </div>
                <div>
                  <label htmlFor="dns-ttl" className="block text-[10px] text-ink-faint uppercase tracking-wide mb-1">TTL (seconds)</label>
                  <input id="dns-ttl"
                    className="input w-full text-xs font-mono"
                    type="number"
                    value={editRecord.ttl}
                    onChange={e => setEditRecord(r => ({ ...r, ttl: parseInt(e.target.value) || 300 }))}
                  />
                </div>
              </div>
              <div>
                <label htmlFor="dns-name" className="block text-[10px] text-ink-faint uppercase tracking-wide mb-1">Name</label>
                <input id="dns-name"
                  className="input w-full text-xs font-mono"
                  value={editRecord.name}
                  onChange={e => setEditRecord(r => ({ ...r, name: e.target.value }))}
                />
              </div>
              <div>
                <label htmlFor="dns-content-value" className="block text-[10px] text-ink-faint uppercase tracking-wide mb-1">Content / Value</label>
                <input id="dns-content-value"
                  className="input w-full text-xs font-mono"
                  value={editRecord.content}
                  onChange={e => setEditRecord(r => ({ ...r, content: e.target.value }))}
                />
              </div>
            </div>
            <div className="px-5 py-3 border-t border-panel-600">
              <button
                onClick={handleEditSave}
                disabled={editSaving || !editRecord.name || !editRecord.content}
                className="btn-primary text-sm px-5 py-2 disabled:opacity-50 flex items-center gap-2"
              >
                {editSaving ? <Loader size={13} className="animate-spin" /> : null}
                OK
              </button>
            </div>
          </div>
        </div>
      )}

      {/* External DNS lookup panel */}
      <div className="panel p-4">
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-[13px] font-semibold text-ink-primary flex items-center gap-2">
            <Search size={14} className="text-brand" /> External DNS Lookup
            {selected && <span className="text-ink-muted font-normal">— {selected}</span>}
          </h2>
          <button
            onClick={() => loadExternal(selected)}
            disabled={extLoading || !selected}
            className="btn-ghost text-xs flex items-center gap-1.5 py-1 px-2 disabled:opacity-50"
          >
            {extLoading ? <Loader size={12} className="animate-spin" /> : <RefreshCw size={12} />}
            Refresh
          </button>
        </div>

        {extLoading && !extLookup ? (
          <div className="text-center py-6 text-ink-muted text-sm">
            <Loader size={16} className="animate-spin inline mr-2" />Querying public DNS…
          </div>
        ) : extLookup ? (
          <div className="space-y-4">

            {/* DNS provider badge */}
            {(() => {
              const provider = detectDnsProvider(extLookup.NS)
                || (() => {
                  // Fall back to PTR-derived company from NS IPs
                  const company = Object.values(extLookup.ns_companies || {}).find(Boolean);
                  return company ? { name: company, url: null } : null;
                })();
              return provider ? (
                <div className="flex items-center gap-2 text-[12px] text-ink-secondary bg-panel-elevated/60 rounded-lg px-3 py-2 border border-panel-border w-fit">
                  <Server size={12} className="text-brand shrink-0" />
                  <span>DNS hosted by <span className="font-semibold text-ink-primary">{provider.name}</span></span>
                  {provider.url && (
                    <a href={provider.url} target="_blank" rel="noopener noreferrer"
                      className="text-brand-light hover:text-brand ml-1 flex items-center gap-0.5">
                      <ExternalLink size={11} /> Visit
                    </a>
                  )}
                </div>
              ) : null;
            })()}

            {/* ── Record columns ── */}
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">

              {/* A records */}
              <div>
                <p className="text-[11px] font-semibold text-ink-muted uppercase tracking-wide mb-2 flex items-center gap-1.5">
                  <span className="w-2 h-2 rounded-full bg-ok" /> A — IPv4
                </p>
                {extLookup.A?.length ? extLookup.A.map((v, i) => {
                  const isOurs = v === extLookup.server_ip;
                  return (
                    <div key={i} className={`font-mono text-xs px-2 py-1 rounded mb-1 flex items-center gap-1.5 ${isOurs ? 'bg-ok/10 text-ok-light border border-ok/20' : 'bg-panel-elevated text-ink-primary'}`}>
                      {isOurs && <CheckCircle size={10} />}
                      {v}
                    </div>
                  );
                }) : <p className="text-xs text-ink-muted">No A record</p>}
              </div>

              {/* AAAA records */}
              <div>
                <p className="text-[11px] font-semibold text-ink-muted uppercase tracking-wide mb-2 flex items-center gap-1.5">
                  <span className="w-2 h-2 rounded-full bg-violet-400" /> AAAA — IPv6
                </p>
                {extLookup.AAAA?.length ? extLookup.AAAA.map((v, i) => (
                  <div key={i} className="font-mono text-xs px-2 py-1 rounded mb-1 flex items-center gap-1.5 bg-bad/10 text-bad-light border border-bad/20">
                    <AlertTriangle size={10} />
                    {v}
                  </div>
                )) : <p className="text-xs text-ink-muted">No AAAA record <span className="text-ok-light">✓</span></p>}
              </div>

              {/* NS with glue IPs */}
              <div>
                <p className="text-[11px] font-semibold text-ink-muted uppercase tracking-wide mb-2 flex items-center gap-1.5">
                  <Server size={11} /> NS — Nameservers
                </p>
                {extLookup.NS?.length ? extLookup.NS.map((ns, i) => {
                  const ips     = extLookup.ns_ips?.[ns] || [];
                  const isOurs  = ips.some(ip => ip === extLookup.server_ip);
                  const company = ips.map(ip => extLookup.ns_companies?.[ip]).find(Boolean) || '';
                  return (
                    <div key={i} className={`text-xs px-2 py-1.5 rounded mb-1 border ${isOurs ? 'bg-ok/10 border-ok/20' : 'bg-panel-elevated border-panel-border'}`}>
                      <div className={`font-mono flex items-center gap-1 ${isOurs ? 'text-ok-light' : 'text-ink-primary'}`}>
                        {isOurs ? <CheckCircle size={10} /> : <XCircle size={10} className="text-warn" />}
                        {ns}
                      </div>
                      {ips.length > 0 && (
                        <div className="text-[11px] text-ink-muted font-mono mt-0.5 pl-3.5">{ips.join(', ')}</div>
                      )}
                      {company && (
                        <div className="text-[11px] text-brand-light mt-0.5 pl-3.5">{company}</div>
                      )}
                    </div>
                  );
                }) : <p className="text-xs text-ink-muted">No NS records</p>}
              </div>

              {/* MX records */}
              <div>
                <p className="text-[11px] font-semibold text-ink-muted uppercase tracking-wide mb-2 flex items-center gap-1.5">
                  <Globe size={11} /> MX — Mail
                </p>
                {extLookup.MX?.length ? extLookup.MX.map((v, i) => (
                  <p key={i} className="font-mono text-xs text-ink-primary bg-panel-elevated px-2 py-1 rounded mb-1">{v}</p>
                )) : <p className="text-xs text-ink-muted">No MX records</p>}
              </div>
            </div>

            {/* SOA */}
            {extLookup.SOA && (
              <div>
                <p className="text-[11px] font-semibold text-ink-muted uppercase tracking-wide mb-2 flex items-center gap-1.5">
                  <Hash size={11} /> SOA — Start of Authority (via 8.8.8.8)
                </p>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
                  {[
                    { label: 'Serial',     val: extLookup.SOA.serial,     highlight: true },
                    { label: 'Primary NS', val: extLookup.SOA.primary_ns, mono: true },
                    { label: 'Hostmaster', val: extLookup.SOA.email },
                    { label: 'Refresh',    val: `${extLookup.SOA.refresh}s` },
                    { label: 'Retry',      val: `${extLookup.SOA.retry}s` },
                    { label: 'Expire',     val: `${extLookup.SOA.expire}s` },
                    { label: 'Min TTL',    val: `${extLookup.SOA.minimum}s` },
                  ].map(({ label, val, highlight, mono }) => (
                    <div key={label} className={`rounded-lg p-2 ${highlight ? 'bg-brand/10 border border-brand/25' : 'bg-panel-elevated'}`}>
                      <p className="text-[10px] text-ink-faint uppercase tracking-wide">{label}</p>
                      <p className={`text-xs mt-0.5 ${highlight ? 'text-brand-light font-bold font-mono' : mono ? 'font-mono text-ink-primary' : 'text-ink-primary'}`}>
                        {val}
                      </p>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        ) : (
          <p className="text-xs text-ink-muted">Select a domain to view external DNS results.</p>
        )}
      </div>
    </div>
  );
}
