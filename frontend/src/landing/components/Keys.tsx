import { useRef } from 'react';
import keyArt from '../art/key.webp';
import { KEY_FACTS } from '../content';
import { useScrollScene } from '../lib/useScrollScene';
import TornEdge from './TornEdge';

export default function Keys() {
  const section = useRef<HTMLElement>(null);
  const key = useRef<HTMLImageElement>(null);

  useScrollScene(section, {
    draw: ({ offset }) => {
      if (key.current) key.current.style.translate = `${(offset * -0.16).toFixed(1)}px 0`;
    },
  });

  return (
    <section className="keys" id="keys" ref={section}>
      <TornEdge side="top" color="brown" seed={6952} />
      <h2>Keep your keys.</h2>
      <img className="key" ref={key} src={keyArt} alt="" width={1500} height={700} loading="lazy" />
      <div className="facts">
        {KEY_FACTS.map((f) => (
          <p key={f.title}>
            <b>{f.title}</b> {f.body}
          </p>
        ))}
      </div>
      <TornEdge side="bottom" color="brown" seed={7929} />
    </section>
  );
}
