import container from '../art/container.webp';
import containers from '../art/containers.webp';
import rack from '../art/rack.webp';
import { HOMES, PROFILES } from '../content';

function Specs({ specs }: { specs: string[][] }) {
  return (
    <dl>
      {specs.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export default function Runs() {
  const { basic, scalable } = PROFILES;
  return (
    <section className="runs" id="runs">
      <div className="wrap">
        <h2>Start small. Or start ready for a crowd.</h2>
        <div className="versus">
          <article>
            <div className="pic">
              <img src={container} alt="" width={1200} height={800} loading="lazy" />
            </div>
            <h3>{basic.name}</h3>
            <p>{basic.summary}</p>
            <Specs specs={basic.specs} />
          </article>
          <article className="big">
            <div className="pic">
              <img src={containers} alt="" width={1400} height={1100} loading="lazy" />
              <img src={rack} alt="" width={900} height={1300} loading="lazy" />
            </div>
            <h3>{scalable.name}</h3>
            <p>{scalable.summary}</p>
            <Specs specs={scalable.specs} />
          </article>
        </div>
        <h3 className="sub">It picks the right home for your app</h3>
        <ul className="homes">
          {HOMES.map((h) => (
            <li key={h.app} className={h.planned ? 'soon' : undefined}>
              <span>{h.app}</span>
              <b>{h.target}</b>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
