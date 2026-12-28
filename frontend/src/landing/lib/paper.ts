// Torn paper edges, drawn from a seed so every render gives the same tear.
import { clamp } from './math';

function random(seed: number) {
  let s = seed;
  return () => (s = (s * 16807) % 2147483647) / 2147483647;
}

/** A wandering line: [position along the edge 0-1, depth 0-1]. */
function jag(steps: number, seed: number): [number, number][] {
  const next = random(seed);
  let y = 0.5;
  return Array.from({ length: steps + 1 }, (_, i) => {
    y += (next() - 0.5) * 0.42 + (0.5 - y) * 0.22;
    if (next() < 0.05) y += (next() - 0.5) * 0.7;
    return [i / steps, clamp(y, 0.08, 0.92)];
  });
}

export interface Tear {
  /** The white fibres that show along a tear. */
  fibre: string;
  sheet: string;
}

/** For a 1000 x 100 viewBox, with the sheet below the tear. */
export function tearAcross(seed: number): Tear {
  const points = jag(110, seed);
  const next = random(seed + 9);
  const trace = (offset: number, wobble: number, base: number) =>
    `M0,${base} ${points
      .map(([x, y]) => `L${(x * 1000).toFixed(1)},${(y * 72 + offset + next() * wobble).toFixed(1)}`)
      .join(' ')} L1000,${base}Z`;
  return { fibre: trace(0, 5, 95), sheet: trace(13, 9, 101) };
}

/** For a 40 x 1000 viewBox, with the sheet to the right of the tear. */
export function tearDown(seed: number): Tear {
  const points = jag(70, seed);
  const next = random(31);
  const trace = (offset: number, wobble: number, base: number) =>
    `M${base},0 ${points
      .map(([y, x]) => `L${(x * 26 + offset + next() * wobble).toFixed(1)},${(y * 1000).toFixed(1)}`)
      .join(' ')} L${base},1000Z`;
  return { fibre: trace(0, 3, 40), sheet: trace(9, 4, 48) };
}
