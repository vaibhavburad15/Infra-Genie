import { useCallback, useEffect, useRef, useState } from 'react';

/**
 * Loads now and again every `seconds`, but only while the browser tab is visible.
 * When `key` changes, late answers for the old key are dropped.
 */
export function usePolled<T>(key: string, load: () => Promise<T>, seconds: number) {
  const [state, setState] = useState<{ key: string; data?: T; error?: string }>({ key });
  const [loading, setLoading] = useState(true);
  const latest = useRef(load);
  const turn = useRef(0);
  useEffect(() => { latest.current = load; });

  const reload = useCallback(async () => {
    const mine = ++turn.current;
    setLoading(true);
    try {
      const data = await latest.current();
      if (mine === turn.current) setState({ key, data });
    } catch (e) {
      const error = e instanceof Error ? e.message : 'Could not load';
      // Keep the last good data of the same key on screen next to the error.
      if (mine === turn.current) setState((s) => ({ key, data: s.key === key ? s.data : undefined, error }));
    } finally {
      if (mine === turn.current) setLoading(false);
    }
  }, [key]);

  useEffect(() => {
    void reload();
    const tick = () => { if (!document.hidden) void reload(); };
    const timer = setInterval(tick, seconds * 1000);
    document.addEventListener('visibilitychange', tick);
    return () => {
      turn.current++;
      clearInterval(timer);
      document.removeEventListener('visibilitychange', tick);
    };
  }, [reload, seconds]);

  return { data: state.data, isCurrent: state.key === key, error: state.error, loading, reload };
}
