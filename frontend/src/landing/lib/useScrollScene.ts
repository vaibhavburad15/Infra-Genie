// Scroll-driven sections. All scenes share one animation loop and one smoothed
// scroll position; the loop runs only while a scene is mounted.
import { createContext, useCallback, useContext, useLayoutEffect, useRef, type RefObject } from 'react';
import { clamp } from './math';

export interface Viewport {
  width: number;
  height: number;
}

export interface Frame {
  /** How far the section has been scrolled through while pinned, 0 to 1. */
  progress: number;
  /** Distance in px from the middle of the viewport to the middle of the section. */
  offset: number;
  /** Eased scroll speed, for things that swing. */
  sway: number;
  view: Viewport;
}

interface SceneHandlers {
  /** Read layout, and set any size that depends on it. Runs on mount and resize. */
  measure?: (view: Viewport) => void;
  /** Write styles for this frame. Only called while the section is near the viewport. */
  draw: (frame: Frame) => void;
}

interface Scene {
  el: HTMLElement;
  handlers: RefObject<SceneHandlers>;
  top: number;
  height: number;
}

const scenes = new Set<Scene>();
let view: Viewport = { width: 0, height: 0 };
let y = 0;
let previousY = 0;
let sway = 0;
let dirty = false;
let raf = 0;
let measureQueued = false;
let observer: ResizeObserver | undefined;

function measureAll() {
  measureQueued = false;
  view = { width: window.innerWidth, height: window.innerHeight };
  // Sizes first, positions second: one section's height moves the ones below it.
  scenes.forEach((s) => s.handlers.current.measure?.(view));
  scenes.forEach((s) => {
    s.top = s.el.getBoundingClientRect().top + window.scrollY;
    s.height = s.el.offsetHeight;
  });
  dirty = true;
}

function queueMeasure() {
  if (measureQueued) return;
  measureQueued = true;
  queueMicrotask(measureAll);
}

function drawAll() {
  scenes.forEach((s) => {
    if (y < s.top - view.height || y > s.top + s.height) return;
    s.handlers.current.draw({
      progress: clamp((y - s.top) / Math.max(1, s.height - view.height)),
      offset: s.top + s.height / 2 - (y + view.height / 2),
      sway,
      view,
    });
  });
}

function tick() {
  const distance = window.scrollY - y;
  // Glide to the target, but jump when it is far away (anchor links, restored scroll).
  const settled = Math.abs(distance) < 0.4 || Math.abs(distance) > view.height * 3;
  y = settled ? window.scrollY : y + distance * 0.16;
  sway += (clamp((y - previousY) * 0.22, -9, 9) - sway) * 0.1;
  previousY = y;
  if (dirty || Math.abs(distance) > 0.3 || Math.abs(sway) > 0.02) {
    dirty = false;
    drawAll();
  }
  raf = requestAnimationFrame(tick);
}

function addScene(scene: Scene) {
  if (scenes.size === 0) {
    y = previousY = window.scrollY;
    sway = 0;
    window.addEventListener('resize', queueMeasure);
    observer = new ResizeObserver(queueMeasure);
    observer.observe(document.body);
    document.fonts.ready.then(queueMeasure);
    raf = requestAnimationFrame(tick);
  }
  scenes.add(scene);
  queueMeasure();
  return () => {
    scenes.delete(scene);
    if (scenes.size > 0) return;
    cancelAnimationFrame(raf);
    window.removeEventListener('resize', queueMeasure);
    observer?.disconnect();
  };
}

/** False when the visitor prefers reduced motion: sections then stack without pinning. */
export const LiveContext = createContext(true);

/**
 * Drives a section from the scroll position. Returns a function that scrolls the
 * page to a given progress within the section.
 */
export function useScrollScene(ref: RefObject<HTMLElement | null>, handlers: SceneHandlers) {
  const live = useContext(LiveContext);
  const latest = useRef(handlers);

  useLayoutEffect(() => {
    latest.current = handlers;
  });

  useLayoutEffect(() => {
    if (!live || !ref.current) return;
    return addScene({ el: ref.current, handlers: latest, top: 0, height: 0 });
  }, [live, ref]);

  return useCallback(
    (progress: number) => {
      const el = ref.current;
      if (!el) return;
      const top = el.getBoundingClientRect().top + window.scrollY;
      window.scrollTo({ top: top + (el.offsetHeight - window.innerHeight) * progress });
    },
    [ref],
  );
}
