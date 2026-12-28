import { useRef, type CSSProperties } from 'react';
import { WISHES } from '../content';
import { clamp } from '../lib/math';
import { useScrollScene } from '../lib/useScrollScene';

/** Tags on a line. The section pins while the line runs sideways. */
export default function Wishes() {
  const section = useRef<HTMLElement>(null);
  const line = useRef<HTMLDivElement>(null);
  const rope = useRef<SVGSVGElement>(null);
  const tags = useRef<(HTMLLIElement | null)[]>([]);
  const travel = useRef(0);

  useScrollScene(section, {
    measure: (view) => {
      if (!section.current || !line.current || !rope.current) return;
      const width = line.current.scrollWidth;
      travel.current = Math.max(0, width - view.width);
      section.current.style.height = `${travel.current + view.height * 1.25}px`;

      // The rope sags between the knots each tag hangs from.
      const knots = tags.current.flatMap((t) => (t ? [t.offsetLeft + t.offsetWidth / 2] : []));
      let d = 'M-20,0';
      let from = -20;
      for (const x of [...knots, width + 20]) {
        d += ` Q${(from + x) / 2},34 ${x},0`;
        from = x;
      }
      rope.current.setAttribute('viewBox', `0 0 ${width} 60`);
      rope.current.style.width = `${width}px`;
      rope.current.querySelectorAll('path').forEach((p) => p.setAttribute('d', d));
    },
    draw: ({ progress, sway }) => {
      if (!line.current) return;
      const p = clamp(progress * 1.06 - 0.02);
      line.current.style.transform = `translate3d(${-p * travel.current}px, 0, 0)`;
      tags.current.forEach((tag, i) => {
        if (tag) tag.style.transform = `rotate(${(sway * (1 + (i % 3) * 0.25) + WISHES[i].tilt).toFixed(2)}deg)`;
      });
    },
  });

  return (
    <section className="wishes" id="wishes" ref={section}>
      <div className="stage">
        <h2>Things people wish for on deploy day</h2>
        <div className="line" ref={line}>
          <svg className="rope" ref={rope} preserveAspectRatio="none" fill="none" aria-hidden="true">
            <path stroke="#8d6236" strokeWidth="7" />
            <path stroke="#d2a878" strokeWidth="4" strokeDasharray="7 6" />
          </svg>
          <ul>
            {WISHES.map((w, i) => (
              <li
                key={w.wish}
                className="tag"
                style={{ '--s': `${w.drop}px` } as CSSProperties}
                ref={(el) => {
                  tags.current[i] = el;
                }}
              >
                <div className="t">
                  <q>{w.wish}</q>
                  <p>
                    <b>Granted.</b>
                    {w.answer}
                  </p>
                </div>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}
