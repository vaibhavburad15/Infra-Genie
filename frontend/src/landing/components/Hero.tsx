import { useRef } from 'react';
import cloudBack from '../art/cloudback.webp';
import containers from '../art/containers.webp';
import genie from '../art/genie.webp';
import lamp from '../art/lamp.webp';
import rack from '../art/rack.webp';
import { ease, span } from '../lib/math';
import { REGISTER_URL } from '../lib/navigation';
import { tearDown } from '../lib/paper';
import { useScrollScene } from '../lib/useScrollScene';
import AppLink from './AppLink';
import TornEdge from './TornEdge';

const EDGE = tearDown(7717);
const LINES = ['It reads the repo.', 'It writes the files.', 'Then it waits for you.'];

/** Scrolling flies the visitor into the genie's cloud, where the three lines appear. */
export default function Hero() {
  const section = useRef<HTMLElement>(null);
  const field = useRef<HTMLDivElement>(null);
  const scene = useRef<HTMLDivElement>(null);
  const backCloud = useRef<HTMLImageElement>(null);
  const lampImg = useRef<HTMLImageElement>(null);
  const lead = useRef<HTMLDivElement>(null);
  const inside = useRef<HTMLDivElement>(null);
  const lines = useRef<(HTMLSpanElement | null)[]>([]);

  useScrollScene(section, {
    draw: ({ progress: p, view }) => {
      if (!field.current || !scene.current || !backCloud.current || !lampImg.current || !lead.current || !inside.current) return;
      const zoom = ease(span(p, 0.02, 0.56));
      const sideBySide = view.width > 900;

      scene.current.style.transform = `translate3d(${-zoom * view.width * 0.13}px, ${zoom * view.height * 0.1}px, 0) scale(${1 + zoom * zoom * 6.5})`;
      lampImg.current.style.transform = `translateY(${zoom * 60}%) rotate(${zoom * -9}deg)`;
      backCloud.current.style.translate = `${zoom * 22}% 0`;

      field.current.style.transformOrigin = sideBySide ? '0 0' : '50% 0';
      field.current.style.transform = sideBySide
        ? `translateX(${-zoom * 47}vw) scaleX(${1 + zoom * 0.95})`
        : `translateY(${-zoom * 40}vh) scaleY(${1 + zoom * 1.6})`;

      lead.current.style.transform = `translateY(${-span(p, 0, 0.3) * 34}vh)`;
      lead.current.style.opacity = String(1 - span(p, 0.1, 0.26));
      lead.current.style.visibility = p > 0.27 ? 'hidden' : 'visible';

      const white = span(p, 0.4, 0.55);
      inside.current.style.opacity = String(white);
      inside.current.style.visibility = white > 0 ? 'visible' : 'hidden';
      lines.current.forEach((line, i) => {
        if (!line) return;
        const shown = ease(span(p, 0.54 + i * 0.1, 0.64 + i * 0.1));
        line.style.opacity = String(shown);
        line.style.transform = `translateY(${(1 - shown) * 0.35}em)`;
      });
    },
  });

  return (
    <section className="hero" id="top" ref={section}>
      <div className="stage">
        <div className="field" ref={field} aria-hidden="true">
          <svg className="edge" viewBox="0 0 40 1000" preserveAspectRatio="none">
            <path fill="#fdfcf8" d={EDGE.fibre} />
            <path fill="var(--brown)" d={EDGE.sheet} />
          </svg>
          <TornEdge side="top" color="brown" seed={4021} />
        </div>
        <div className="scene" ref={scene} aria-hidden="true">
          <img className="s-back" ref={backCloud} src={cloudBack} alt="" width={1500} height={900} />
          <img className="s-rack" src={rack} alt="" width={900} height={1300} />
          <img className="s-box" src={containers} alt="" width={1400} height={1100} />
          <img className="s-genie" src={genie} alt="" width={1500} height={1500} />
          <img className="s-lamp" ref={lampImg} src={lamp} alt="" width={1500} height={1000} />
        </div>
        <div className="lead" ref={lead}>
          <h1>Your wish is my deployment.</h1>
          <div className="pitch">
            <p>
              Infra Genie reads your code, writes the Dockerfile, Terraform and pipeline it needs, and deploys it to
              your own AWS account. Nothing is created until you approve the plan.
            </p>
            <p className="acts">
              <AppLink className="cta" href={REGISTER_URL}>
                Start a project
              </AppLink>
              <a className="link" href="#plan">
                Try a sample plan
              </a>
            </p>
          </div>
        </div>
        <div className="inside" ref={inside}>
          <p>
            {LINES.map((line, i) => (
              <span
                key={line}
                ref={(el) => {
                  lines.current[i] = el;
                }}
              >
                {line}{' '}
              </span>
            ))}
          </p>
        </div>
      </div>
    </section>
  );
}
