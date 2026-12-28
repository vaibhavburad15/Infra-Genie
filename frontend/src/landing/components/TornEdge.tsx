import { useMemo } from 'react';
import { tearAcross } from '../lib/paper';

interface TornEdgeProps {
  side: 'top' | 'bottom';
  /** Colour of the section the edge belongs to. */
  color: 'navy' | 'brown';
  seed: number;
}

export default function TornEdge({ side, color, seed }: TornEdgeProps) {
  const tear = useMemo(() => tearAcross(seed), [seed]);
  return (
    <svg className={`tear ${side}`} viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true">
      <path fill="#fdfcf8" d={tear.fibre} />
      <path fill={`var(--${color})`} d={tear.sheet} />
    </svg>
  );
}
