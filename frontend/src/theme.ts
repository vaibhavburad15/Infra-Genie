// Workspace color theme: persisted choice, shared by every component that needs it.
// AuthGate applies it to <html>; index.html applies it before first paint.
import { useSyncExternalStore } from 'react';

export type Theme = 'light' | 'dark';

/** Keep in step with the inline script in index.html. */
const STORAGE_KEY = 'app-theme';

function readStored(): Theme {
  try {
    return localStorage.getItem(STORAGE_KEY) === 'dark' ? 'dark' : 'light';
  } catch {
    return 'light';
  }
}

let current: Theme = readStored();
const listeners = new Set<() => void>();

function update(next: Theme) {
  if (next === current) return;
  current = next;
  listeners.forEach((l) => l());
}

export function setTheme(next: Theme) {
  try {
    localStorage.setItem(STORAGE_KEY, next);
  } catch {
    // Storage unavailable: the choice still applies for this visit.
  }
  update(next);
}

// Follow changes made in other tabs.
window.addEventListener('storage', (e) => {
  if (e.key === STORAGE_KEY || e.key === null) update(readStored());
});

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useTheme(): Theme {
  return useSyncExternalStore(subscribe, () => current);
}
