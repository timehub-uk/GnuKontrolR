import { useEffect, useRef } from 'react';
import { Terminal } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import api from '../utils/api';
import { wsUrl } from '../utils/ws';

export default function TerminalPage() {
  const containerRef = useRef(null);
  const { user } = useAuth();
  const allowed = user?.role === 'superadmin';

  useEffect(() => {
    if (!allowed) return;
    let term, ws, resizeObs;
    let left = false;
    (async () => {
      const { Terminal: XTerm } = await import('xterm');
      const { FitAddon }        = await import('xterm-addon-fit');
      await import('xterm/css/xterm.css');

      if (left) return;

      term = new XTerm({ theme: { background: '#0a0f1e', foreground: '#e2e8f0', cursor: '#3b82f6' }, fontSize: 13, fontFamily: '"Cascadia Code", "Fira Code", monospace', cursorBlink: true });
      const fitAddon = new FitAddon();
      term.loadAddon(fitAddon);
      term.open(containerRef.current);
      fitAddon.fit();

      resizeObs = new ResizeObserver(() => fitAddon.fit());
      resizeObs.observe(containerRef.current);

      let token;
      try {
        ({ data: { ws_token: token } } = await api.get('/api/terminal/token'));
      } catch (e) {
        term.writeln(`\x1b[31m${e.response?.data?.detail || 'Could not open a terminal'}\x1b[0m`);
        return;
      }
      if (left) return;
      ws = new WebSocket(wsUrl(`/api/terminal/ws?ws_token=${encodeURIComponent(token)}`));
      ws.onopen    = () => term.writeln('\x1b[32mConnected\x1b[0m\r\n');
      ws.onmessage = e => term.write(e.data);
      ws.onclose   = () => left || term.writeln('\r\n\x1b[31mConnection closed\x1b[0m');
      term.onData(data => ws.readyState === 1 && ws.send(data));
      term.onResize(({ cols, rows }) => {
        if (ws.readyState === 1) ws.send(JSON.stringify({ type: 'resize', cols, rows }));
      });
    })();
    return () => { left = true; resizeObs?.disconnect(); ws?.close(); term?.dispose(); };
  }, [allowed]);

  return (
    <div className="space-y-4 h-full flex flex-col">
      <h1 className="text-xl font-bold text-ink-primary flex items-center gap-2"><Terminal size={20} />Web Terminal</h1>
      {!allowed && <p className="text-sm text-ink-muted">Only a superadmin can use the terminal.</p>}
      <div ref={containerRef} hidden={!allowed} className="flex-1 rounded-xl overflow-hidden border border-panel-subtle min-h-96" />
    </div>
  );
}
