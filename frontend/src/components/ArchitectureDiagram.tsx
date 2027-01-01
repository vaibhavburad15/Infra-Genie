/**
 * ArchitectureDiagram
 *
 * Read-only, top-to-bottom picture of the LLM-generated architecture graph.
 * Each node sits one row below whatever calls it. Connections between
 * neighbouring rows are drawn directly; longer ones travel in lanes beside the
 * diagram so no line runs through a box.
 */
import { useMemo } from 'react';
import {
  ReactFlow, Background, Controls, BaseEdge, EdgeLabelRenderer, BackgroundVariant, MarkerType, Handle, Position,
  type Node, type Edge, type EdgeProps,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import {
  Activity, ArrowRight, Box, Cloud, Database, Globe, HardDrive, Layers, Lock, Monitor, Server, Zap, type LucideIcon,
} from 'lucide-react';
import type { ArchitectureGraph, ArchNode } from '@/api';
import { useTheme } from '@/theme';
import { layoutArchitecture, NODE_H, NODE_W } from './project-details/architectureLayout';
import { ArchitectureNotes } from './project-details/views';
import { Block } from './project-details/shared';

const KINDS: Record<string, { label: string; icon: LucideIcon; color: string }> = {
  gateway:    { label: 'Entry point', icon: Globe, color: '#d97706' },
  frontend:   { label: 'Website', icon: Monitor, color: '#7c3aed' },
  service:    { label: 'Service', icon: Server, color: '#2563eb' },
  database:   { label: 'Database', icon: Database, color: '#059669' },
  cache:      { label: 'Cache', icon: Zap, color: '#dc2626' },
  queue:      { label: 'Queue', icon: Layers, color: '#db2777' },
  storage:    { label: 'File storage', icon: HardDrive, color: '#0284c7' },
  cdn:        { label: 'Content delivery', icon: Cloud, color: '#16a34a' },
  auth:       { label: 'Sign-in', icon: Lock, color: '#ca8a04' },
  monitoring: { label: 'Monitoring', icon: Activity, color: '#6b7280' },
};
const kindOf = (type: string) => KINDS[type] ?? { label: type || 'Component', icon: Box, color: '#6b7280' };

function ArchNodeComponent({ data }: { data: ArchNode }) {
  const kind = kindOf(data.type);
  const Icon = kind.icon;
  return (
    <div
      className="flex flex-col justify-center rounded-xl border border-gray-300 bg-white px-3 shadow-sm"
      style={{ width: NODE_W, height: NODE_H, borderTop: `3px solid ${kind.color}` }}
      title={[data.label, data.description].filter(Boolean).join(': ')}
    >
      <Handle type="target" position={Position.Top} className="!opacity-0" />
      <div className="flex items-center gap-2">
        <Icon size={15} style={{ color: kind.color }} className="shrink-0" />
        <span className="truncate text-[13px] font-semibold text-gray-800">{data.label}</span>
      </div>
      <p className="mt-0.5 line-clamp-2 text-[11px] leading-[15px] text-gray-500">{data.description || kind.label}</p>
      <Handle type="source" position={Position.Bottom} className="!opacity-0" />
    </div>
  );
}

function ArchEdgeComponent({ id, data, markerEnd, style }: EdgeProps) {
  const { path, labelX, labelY, label } = data as { path: string; labelX: number; labelY: number; label?: string };
  return (
    <>
      <BaseEdge id={id} path={path} markerEnd={markerEnd} style={style} />
      {label && (
        <EdgeLabelRenderer>
          <span
            className="pointer-events-none absolute max-w-[120px] truncate rounded bg-white px-1.5 text-[11px] leading-4 text-gray-600"
            style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)` }}
          >
            {label}
          </span>
        </EdgeLabelRenderer>
      )}
    </>
  );
}

const nodeTypes = { archNode: ArchNodeComponent };
const edgeTypes = { archEdge: ArchEdgeComponent };

export default function ArchitectureDiagram({ graph }: { graph: ArchitectureGraph }) {
  const theme = useTheme();
  const { nodes, edges, bounds, names } = useMemo(() => {
    const layout = layoutArchitecture(graph.nodes, graph.edges ?? []);
    return {
      bounds: layout.bounds,
      names: new Map(graph.nodes.map((n) => [n.id, n.label || n.id])),
      nodes: graph.nodes.filter((n) => layout.positions[n.id]).map((n): Node => ({
        id: n.id, type: 'archNode', position: layout.positions[n.id], data: { ...n }, width: NODE_W, height: NODE_H,
      })),
      edges: layout.edges.map((e, i): Edge => ({
        id: `e-${i}`, type: 'archEdge', source: e.source, target: e.target, data: { ...e },
        style: { stroke: 'var(--color-gray-400)', strokeWidth: 1.5 },
        markerEnd: { type: MarkerType.ArrowClosed, color: 'var(--color-gray-400)', width: 18, height: 18 },
      })),
    };
  }, [graph]);

  if (!graph.nodes.length) {
    return <p className="py-8 text-center text-sm text-gray-500">No architecture diagram was generated. Re-analyze the project to try again.</p>;
  }

  return (
    <div className="grid items-start gap-7 xl:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]">
      <div
        className="w-full overflow-hidden rounded-xl border border-gray-200"
        style={{ aspectRatio: `${bounds.width} / ${bounds.height}`, minHeight: 240, maxHeight: Math.max(bounds.height + 48, 320) }}
        role="img"
        aria-label="Architecture diagram. The same connections are listed below."
      >
        <ReactFlow
          key={`${bounds.width}x${bounds.height}`}
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          colorMode={theme}
          onInit={(flow) => { void flow.fitBounds(bounds, { padding: 0.04 }); }}
          minZoom={0.3}
          maxZoom={1.5}
          nodesDraggable={false}
          nodesConnectable={false}
          nodesFocusable={false}
          edgesFocusable={false}
          elementsSelectable={false}
          zoomOnScroll={false}
          preventScrolling={false}
          proOptions={{ hideAttribution: true }}
        >
          <Background variant={BackgroundVariant.Dots} gap={18} size={1} color="var(--color-gray-200)" />
          <Controls showInteractive={false} className="!rounded-lg !border !border-gray-200 !shadow-none" />
        </ReactFlow>
      </div>

      <div className="space-y-7">
      {edges.length > 0 && (
        <Block title="How the parts connect">
          <ul className="card divide-y divide-gray-100">
            {edges.map((e) => (
              <li key={e.id} className="flex flex-wrap items-center gap-x-2.5 gap-y-1 px-4 py-2.5 text-sm">
                <span className="font-medium text-gray-800">{names.get(e.source)}</span>
                <ArrowRight size={14} className="text-gray-400" aria-label="to" />
                <span className="font-medium text-gray-800">{names.get(e.target)}</span>
                {typeof e.data?.label === 'string' && <span className="text-[13px] text-gray-500 sm:ml-auto">{e.data.label}</span>}
              </li>
            ))}
          </ul>
        </Block>
      )}
      {graph.notes?.length > 0 && <ArchitectureNotes notes={graph.notes} />}
      </div>
    </div>
  );
}
