import { useState, useEffect } from 'react';
import { Shield, Bug, RefreshCw, AlertTriangle } from 'lucide-react';
import api from '../utils/api';

export default function InternalToolsPage() {
  const [audit, setAudit] = useState(null);
  const [debug, setDebug] = useState(null);
  const [loading, setLoading] = useState(false);

  const runAudit = async () => {
    setLoading(true);
    try {
      const r = await api.get('/api/internal/security-audit');
      setAudit(r.data);
    } catch (e) {
      setAudit({ error: e.response?.data?.detail || 'Failed' });
    } finally {
      setLoading(false);
    }
  };

  const runDebug = async () => {
    setLoading(true);
    try {
      const r = await api.get('/api/internal/debug');
      setDebug(r.data);
    } catch (e) {
      setDebug({ error: e.response?.data?.detail || 'Failed' });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { runAudit(); runDebug(); }, []);

  return (
    <div className="p-6 space-y-6">
      <h1 className="text-2xl font-bold flex items-center gap-2"><Shield className="w-6 h-6" /> Internal Security Auditor & Debugger</h1>
      <div className="flex gap-3">
        <button onClick={runAudit} className="btn-primary flex items-center gap-2"><RefreshCw className="w-4 h-4" /> Run Security Audit</button>
        <button onClick={runDebug} className="btn-secondary flex items-center gap-2"><Bug className="w-4 h-4" /> Refresh Debug Info</button>
      </div>
      {loading && <p className="text-ink-muted">Loading...</p>}
      {audit && (
        <div className="card p-4">
          <h2 className="font-semibold mb-2">Security Audit — {audit.count} finding(s)</h2>
          {audit.findings?.length ? audit.findings.map((f, i) => (
            <div key={i} className="flex items-start gap-2 py-1">
              <AlertTriangle className={`w-4 h-4 mt-0.5 ${f.severity === 'high' ? 'text-red-400' : f.severity === 'medium' ? 'text-yellow-400' : 'text-blue-400'}`} />
              <span className="text-sm">[{f.severity}] {f.item}</span>
            </div>
          )) : <p className="text-sm text-green-400">No findings.</p>}
        </div>
      )}
      {debug && (
        <div className="card p-4">
          <h2 className="font-semibold mb-2">Debug Info</h2>
          <pre className="text-xs overflow-auto max-h-96 bg-panel-base p-3 rounded">{JSON.stringify(debug, null, 2)}</pre>
        </div>
      )}
    </div>
  );
}
