import { useRef, useState, type CSSProperties } from 'react';
import { AGENTS } from '../content';
import { clamp } from '../lib/math';
import { useScrollScene } from '../lib/useScrollScene';

/** Scrolling steps through the agents; clicking a name scrolls to it. */
export default function Agents() {
  const section = useRef<HTMLElement>(null);
  const [{ active, previous }, setShown] = useState({ active: 0, previous: -1 });

  const scrollTo = useScrollScene(section, {
    draw: ({ progress }) => {
      const next = clamp(Math.floor(progress * AGENTS.length), 0, AGENTS.length - 1);
      setShown((s) => (s.active === next ? s : { active: next, previous: s.active }));
    },
  });

  return (
    <section className="agents" id="agents" ref={section}>
      <div className="stage">
        <div className="who">
          <h2>Ten specialists live in the lamp.</h2>
          <p>
            One reads your project, one maps its services and one designs the architecture. The other seven write what
            you see here.
          </p>
          <ol className="agentlist">
            {AGENTS.map((a, i) => (
              <li key={a.name} className={i === active ? 'on' : undefined}>
                <button type="button" onClick={() => scrollTo((i + 0.5) / AGENTS.length)}>
                  {a.name}
                </button>
                <div className="more">
                  <div>
                    <p>{a.description}</p>
                    <div className="files">
                      {a.files.map((f) => (
                        <span key={f}>{f}</span>
                      ))}
                    </div>
                    <img className="solo" src={a.art} alt="" loading="lazy" />
                  </div>
                </div>
              </li>
            ))}
          </ol>
        </div>
        <div className="poster" aria-hidden="true">
          {AGENTS.map((a, i) => (
            <i
              key={a.name}
              className={i === active ? 'on' : i === previous ? 'was' : undefined}
              style={{ '--c': `var(--${a.backdrop})`, zIndex: i === active ? 2 : i === previous ? 1 : 0 } as CSSProperties}
            />
          ))}
          {AGENTS.map((a, i) => (
            <img key={a.name} className={i === active ? 'on' : undefined} style={{ zIndex: 3 }} src={a.art} alt="" />
          ))}
        </div>
      </div>
    </section>
  );
}
