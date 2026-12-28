/**
 * WebSocket helper that reconnects by itself, waiting longer after each failure.
 *
 * The browser sends the session cookie with the connection, so no token goes in the
 * address, where servers and proxies would log it.
 */
import { renewSession } from './api';

const MIN_RETRY_MS = 1_000;
const MAX_RETRY_MS = 30_000;
const BACKOFF_MULT = 1.8;
const UNAUTHORIZED = 4001;
const REFUSED = 1006;   // closed before it opened: the server gives no reason

export function wsUrl(path) {
  return `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}${path}`;
}

/**
 * @param {string}   path       e.g. '/api/server/ws/stats'
 * @param {function} onMessage  called with the parsed JSON of each message
 * @param {function} [onClose]  called each time the socket closes
 * @param {function} [onOpen]   called each time the socket opens or re-opens
 */
export function createWS(path, onMessage, onClose, onOpen) {
  let ws;
  let retryMs = MIN_RETRY_MS;
  let retryTimer = null;
  let destroyed = false;

  function connect() {
    if (destroyed) return;
    let opened = false;
    ws = new WebSocket(wsUrl(path));

    ws.onopen = () => {
      opened = true;
      retryMs = MIN_RETRY_MS;
      onOpen?.();
    };

    ws.onmessage = e => {
      let data;
      try { data = JSON.parse(e.data); } catch { return; }
      onMessage(data);
    };

    ws.onclose = ({ code }) => {
      if (destroyed) return;
      onClose?.();
      retryTimer = setTimeout(async () => {
        retryMs = Math.min(retryMs * BACKOFF_MULT, MAX_RETRY_MS);
        // The session cookie may have run out
        if (code === UNAUTHORIZED || (code === REFUSED && !opened)) await renewSession();
        connect();
      }, retryMs);
    };
  }

  connect();

  return {
    /** Close for good. */
    close() {
      destroyed = true;
      clearTimeout(retryTimer);
      ws.close();
    },
  };
}
