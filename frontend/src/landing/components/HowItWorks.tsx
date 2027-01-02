import { useRef, useState } from 'react';
import container from '../art/container.webp';
import { STOPS } from '../content';
import { clamp } from '../lib/math';
import { useScrollScene } from '../lib/useScrollScene';

const WIDTH = 1200;
const HEIGHT = 560;
const MIDDLE = 285;
/** Width of the container, in the same units as the road, and its smallest size in px. */
const TRUCK = 180;
const TRUCK_MIN = 76;

/** The infinity loop from the logo: a point on the road for t in 0 to 1. */
function roadAt(t: number): [number, number] {
  const a = t * Math.PI * 2 + Math.PI / 2;
  const k = 1 + Math.sin(a) ** 2;
  return [WIDTH / 2 + (455 * Math.cos(a)) / k, MIDDLE + (600 * Math.sin(a) * Math.cos(a)) / k];
}

const ROAD = `${Array.from({ length: 181 }, (_, i) => {
  const [x, y] = roadAt(i / 180);
  return `${i ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`;
}).join('')}Z`;

const MARKERS = STOPS.map((s) => {
  const [x, y] = roadAt(s.at);
  const loopCentre = x < WIDTH / 2 ? 345 : 855;
  return { name: s.name, x, y, labelX: x + (loopCentre - x) * s.inset, labelY: y + (MIDDLE - y) * 0.52 + 12 };
});

export default function HowItWorks() {
  const section = useRef<HTMLElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const road = useRef<SVGSVGElement>(null);
  const truck = useRef<HTMLImageElement>(null);
  const fit = useRef({ x: 0, y: 0, scale: 1 });
  const [stop, setStop] = useState(0);

  useScrollScene(section, {
    measure: () => {
      if (!road.current || !box.current) return;
      const r = road.current.getBoundingClientRect();
      const b = box.current.getBoundingClientRect();
      const scale = Math.min(r.width / WIDTH, r.height / HEIGHT);
      if (truck.current) truck.current.style.width = `${Math.max(TRUCK_MIN, TRUCK * scale)}px`;
      fit.current = {
        scale,
        x: r.left - b.left + (r.width - WIDTH * scale) / 2,
        y: r.top - b.top + (r.height - HEIGHT * scale) / 2,
      };
    },
    draw: ({ progress }) => {
      const img = truck.current;
      if (!img) return;
      const t = STOPS[0].at - 0.03 + progress * 0.93;
      const [x, y] = roadAt(t);
      const lean = clamp((roadAt(t + 0.01)[0] - x) / 20, -1, 1) * 5;
      const { x: left, y: top, scale } = fit.current;
      img.style.transform = `translate3d(${left + x * scale - img.offsetWidth / 2}px, ${top + y * scale - img.offsetHeight * 0.66}px, 0) rotate(${lean.toFixed(1)}deg)`;
      setStop(Math.max(0, STOPS.findLastIndex((s) => t >= s.at - 0.045)));
    },
  });

  return (
    <section className="loop" id="how" ref={section}>
      <div className="stage">
        <h2>From repo to running, and round again</h2>
        <div className="road" ref={box} aria-hidden="true">
          <svg ref={road} viewBox={`0 0 ${WIDTH} ${HEIGHT}`}>
            <g fill="none" strokeLinejoin="round">
              <path d={ROAD} stroke="var(--navy)" strokeWidth="92" />
              <path d={ROAD} stroke="#bd6b38" strokeWidth="60" />
              <path d={ROAD} stroke="var(--sheet)" strokeWidth="5" strokeDasharray="26 22" />
            </g>
            {MARKERS.map((m, i) => (
              <g key={m.name}>
                <circle cx={m.x} cy={m.y} r="19" fill={i <= stop ? 'var(--navy)' : 'var(--sheet)'} stroke="var(--navy)" strokeWidth="7" />
                <text x={m.labelX} y={m.labelY} className={i === stop ? 'on' : undefined}>
                  {m.name}
                </text>
              </g>
            ))}
          </svg>
          <img className="truck" ref={truck} src={container} alt="" width={1200} height={800} />
        </div>
        <ol className="stops">
          {STOPS.map((s, i) => (
            <li key={s.name} className={i === stop ? 'on' : undefined}>
              <b>{s.name}</b>
              {s.description}
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}
