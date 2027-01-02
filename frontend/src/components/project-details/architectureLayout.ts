/** Row layout and connection routing for the architecture diagram. */
import type { ArchEdge, ArchNode } from '@/api';

export const NODE_W = 196;
export const NODE_H = 78;
const GAP_X = 32;
const GAP_Y = 84;
const LABEL_H = 18;

export interface RoutedEdge extends ArchEdge { path: string; labelX: number; labelY: number }
interface Point { x: number; y: number }

/** How close each kind normally is to the user; used to tell replies from calls. */
const DEPTH: Record<string, number> = { gateway: 0, cdn: 1, frontend: 2, auth: 3, service: 3, queue: 4, cache: 4, database: 4, storage: 4, monitoring: 5 };

export function layoutArchitecture(nodes: ArchNode[], allEdges: ArchEdge[]) {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const edges = allEdges.filter((e) => byId.has(e.source) && byId.has(e.target) && e.source !== e.target);
  const depth = (id: string) => DEPTH[byId.get(id)!.type] ?? 3;

  // Edges that lead away from the user decide the rows first.
  const down = new Map<string, string[]>(nodes.map((n) => [n.id, []]));
  const reaches = (from: string, to: string, seen = new Set<string>()): boolean => {
    if (from === to) return true;
    if (seen.has(from)) return false;
    seen.add(from);
    return down.get(from)!.some((next) => reaches(next, to, seen));
  };
  const outward = edges.filter((e) => depth(e.target) >= depth(e.source));
  // The rest (such as a queue feeding a worker) follow where they close no loop.
  const inward = edges.filter((e) => depth(e.target) < depth(e.source));
  for (const e of [...outward, ...inward]) {
    if (!reaches(e.target, e.source)) down.get(e.source)!.push(e.target);
  }

  // Row = longest chain of callers above the node.
  const row: Record<string, number> = Object.fromEntries(nodes.map((n) => [n.id, 0]));
  for (let pass = 0; pass < nodes.length; pass++) {
    for (const [source, targets] of down) for (const t of targets) row[t] = Math.max(row[t], row[source] + 1);
  }
  const rows: string[][] = [];
  for (const n of nodes) (rows[row[n.id]] ??= []).push(n.id);

  // Put each node under the average position of its callers to avoid crossings.
  const center: Record<string, number> = {};
  const positions: Record<string, Point> = {};
  rows.forEach((ids, r) => {
    const wanted = (id: string) => {
      const callers = [...down].filter(([s, targets]) => targets.includes(id) && center[s] !== undefined).map(([s]) => center[s]);
      return callers.length ? callers.reduce((a, b) => a + b, 0) / callers.length : 0;
    };
    const order = new Map(ids.map((id) => [id, wanted(id)]));
    ids.sort((a, b) => order.get(a)! - order.get(b)!);
    const width = ids.length * NODE_W + (ids.length - 1) * GAP_X;
    ids.forEach((id, i) => {
      const x = -width / 2 + i * (NODE_W + GAP_X);
      positions[id] = { x, y: r * (NODE_H + GAP_Y) };
      center[id] = x + NODE_W / 2;
    });
  });

  let left = Math.min(...nodes.map((n) => positions[n.id].x));
  let right = Math.max(...nodes.map((n) => positions[n.id].x + NODE_W));
  const bottom = rows.length * (NODE_H + GAP_Y) - GAP_Y;
  const placed: Point[] = [];
  const free = (p: Point) => placed.every((q) => Math.abs(p.x - q.x) > 84 || Math.abs(p.y - q.y) > LABEL_H);
  const lanes = { left: 0, right: 0 };

  const routed = edges.map((e): RoutedEdge => {
    const span = row[e.target] - row[e.source];
    const from = positions[e.source];
    const to = positions[e.target];
    const isDown = span > 0;
    // Replies use their own side of the box so they never cover the call itself.
    const shift = isDown ? 0 : -46;
    const a = { x: center[e.source] + shift, y: isDown ? from.y + NODE_H : from.y };
    const b = { x: center[e.target] + shift, y: isDown ? to.y : to.y + NODE_H };

    if (Math.abs(span) === 1) {
      const mid = (a.y + b.y) / 2;
      const at = (t: number): Point => ({
        x: a.x + (b.x - a.x) * (3 * t * t - 2 * t * t * t),
        y: (1 - t) ** 3 * a.y + 3 * (1 - t) ** 2 * t * mid + 3 * (1 - t) * t * t * mid + t ** 3 * b.y,
      });
      const label = [0.5, 0.35, 0.65, 0.22, 0.78].map(at).find(free) ?? at(0.5);
      placed.push(label);
      return { ...e, path: `M${a.x},${a.y} C${a.x},${mid} ${b.x},${mid} ${b.x},${b.y}`, labelX: label.x, labelY: label.y };
    }

    const side = isDown ? 'right' : 'left';
    const n = lanes[side]++;
    const dir = side === 'right' ? 1 : -1;
    const lane = side === 'right' ? (right += n ? 76 : 44) : (left -= n ? 76 : 44);
    const inset = 14 + (n % 4) * 7;
    const step = isDown ? 1 : -1;
    // A same-row connection goes up and over, so both ends turn the same way.
    const y1 = a.y + step * inset;
    const y2 = span === 0 ? to.y + NODE_H + inset : b.y - step * inset;
    const r = 8;
    const turn1 = lane > a.x ? 1 : -1;
    const turn2 = b.x > lane ? 1 : -1;
    const along = y2 > y1 ? 1 : -1;
    const end = y2 > b.y ? -1 : 1;
    const path = [
      `M${a.x},${a.y} L${a.x},${y1 - step * r} Q${a.x},${y1} ${a.x + turn1 * r},${y1}`,
      `L${lane - turn1 * r},${y1} Q${lane},${y1} ${lane},${y1 + along * r}`,
      `L${lane},${y2 - along * r} Q${lane},${y2} ${lane + turn2 * r},${y2}`,
      `L${b.x - turn2 * r},${y2} Q${b.x},${y2} ${b.x},${y2 + end * r} L${b.x},${b.y}`,
    ].join(' ');
    const label = { x: lane, y: (y1 + y2) / 2 };
    placed.push(label);
    if (dir > 0) right = lane; else left = lane;
    return { ...e, path, labelX: label.x, labelY: label.y };
  });

  const pad = { left: lanes.left ? 48 : 12, right: lanes.right ? 48 : 12 };
  const top = lanes.left ? -44 : -12;
  return {
    positions,
    edges: routed,
    bounds: { x: left - pad.left, y: top, width: right - left + pad.left + pad.right, height: bottom - top + (lanes.left ? 44 : 12) },
  };
}
