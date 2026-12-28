import { useState, useEffect, useCallback } from 'react';
import api from '../utils/api';

/** Fetch a list of checks and keep it fresh. Pass enabled: false to pause. */
export function useLiveCheck(endpoint, { interval = 15000, enabled = true } = {}) {
  const [checks, setChecks]   = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError]     = useState(null);

  const load = useCallback(async () => {
    try {
      const { data } = await api.get(endpoint);
      setChecks(Array.isArray(data?.checks) ? data.checks : []);
      setError(null);
    } catch (e) {
      setError(e?.response?.data?.detail || 'Check failed');
    } finally {
      setLoading(false);
    }
  }, [endpoint]);

  useEffect(() => {
    if (!enabled || !endpoint) return;
    load();
    const timer = setInterval(load, interval);
    return () => clearInterval(timer);
  }, [endpoint, interval, enabled, load]);

  const refresh = useCallback(() => {
    setLoading(true);
    load();
  }, [load]);

  return { checks, loading, error, refresh };
}
