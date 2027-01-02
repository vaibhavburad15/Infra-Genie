/** The moment under the pointer and the chart it is on. Only that chart reacts. */
import { createContext, useContext, useSyncExternalStore } from 'react';

export interface Cursor { time: number; chart: string }

export class CursorStore {
  private value: Cursor | null = null;
  private listeners = new Set<() => void>();
  get = () => this.value;
  set = (next: Cursor | null) => {
    if (next?.time === this.value?.time && next?.chart === this.value?.chart) return;
    this.value = next;
    this.listeners.forEach((l) => l());
  };
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };
}

export const CursorContext = createContext(new CursorStore());

/** Only the small parts that follow the pointer use this, so the charts themselves stay still. */
export function useCursor(chart: string): Cursor | null {
  const store = useContext(CursorContext);
  return useSyncExternalStore(store.subscribe, () => { const now = store.get(); return now?.chart === chart ? now : null; });
}
