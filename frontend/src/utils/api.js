/**
 * Axios instance for all panel API calls.
 *
 * Security: Tokens stored in MEMORY only (not localStorage) to prevent
 * XSS-based token theft. httpOnly cookies handle session persistence
 * across page reloads via GET /api/auth/session.
 *
 * Request tracing
 * ───────────────
 * Every request is stamped with a UUID event ID in X-Request-ID.
 * The server echoes it back in the response header.
 * The last event ID is stored in api.lastEventId for display in error
 * messages / support UI so admins can correlate a UI error with server logs.
 */
import axios from 'axios';

function uuidv4() {
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
    const r = (crypto.getRandomValues(new Uint8Array(1))[0] & 15);
    return (c === 'x' ? r : (r & 0x3 | 0x8)).toString(16);
  });
}

const api = axios.create({
  baseURL: '/',
  withCredentials: true,  // Send httpOnly cookies for session/refresh endpoints
});

// ── In-memory token (NOT localStorage — XSS-safe) ────────────────────────
let _accessToken = null;

export function setAccessToken(token) {
  _accessToken = token;
  if (token) {
    api.defaults.headers.common['Authorization'] = `Bearer ${token}`;
  } else {
    delete api.defaults.headers.common['Authorization'];
  }
}

export function getAccessToken() {
  return _accessToken;
}

export function clearAccessToken() {
  setAccessToken(null);
}

// Track the most recent event ID for error reporting
api.lastEventId = null;

// ── Outgoing: stamp every request with a fresh UUID event ID ─────────────────
api.interceptors.request.use(config => {
  const eventId = uuidv4();

  // Bearer token is already set via setAccessToken() on api.defaults.headers
  config.headers['X-Request-ID'] = eventId;

  // Stash it so the response interceptor can read it even if the server
  // doesn't echo it back (e.g. network error before a response arrives).
  config._eventId = eventId;
  return config;
});

// ── Session renewal ──────────────────────────────────────────────────────────
const AUTH_PATHS = ['/api/auth/session', '/api/auth/token', '/api/auth/mfa-verify', '/api/auth/logout'];

let _renewal = null;

/** Get a new access token from the session cookies. Resolves to false when signed out. */
export function renewSession() {
  const ask = () => api.get('/api/auth/session').then(
    r => { setAccessToken(r.data.access_token); return true; },
    () => false,
  );
  // A refresh token works once, so tabs take turns: the next one finds the new cookies
  _renewal ??= Promise.resolve(navigator.locks ? navigator.locks.request('gnukontrolr-session', ask) : ask())
    .finally(() => { _renewal = null; });
  return _renewal;
}

/** Load a long list page by page. Calls onRows with everything loaded so far. */
export async function loadPages(url, onRows, pageSize = 200) {
  const rows = [];
  for (;;) {
    const { data } = await api.get(url, { params: { limit: pageSize, offset: rows.length } });
    rows.push(...data);
    onRows([...rows]);
    if (data.length < pageSize) return;
  }
}

// ── Incoming: capture echoed event ID, renew the session on 401 ────────────────────────────
api.interceptors.response.use(
  res => {
    api.lastEventId = res.headers['x-request-id'] || res.config._eventId || null;
    return res;
  },
  async err => {
    // Prefer the server-echoed ID; fall back to the one we generated
    api.lastEventId =
      err.response?.headers?.['x-request-id'] ||
      err.config?._eventId ||
      null;

    const { response, config } = err;
    if (response?.status === 401 && config && !AUTH_PATHS.some(path => config.url?.includes(path))) {
      // The access token is short-lived: get a new one and repeat the request once
      if (!config._retried && await renewSession()) {
        return api({ ...config, _retried: true, headers: { ...config.headers, Authorization: `Bearer ${_accessToken}` } });
      }
      clearAccessToken();
      if (location.pathname !== '/login') location.href = '/login';
    }
    if (response?.status === 403 && response.headers['x-mfa-required'] && location.pathname !== '/mfa') {
      location.href = '/mfa';
    }
    return Promise.reject(err);
  }
);

export default api;
