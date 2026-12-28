import { QUESTIONS } from '../content';

export default function Questions() {
  return (
    <section className="faq" id="questions">
      <div className="wrap">
        <h2>Before you rub the lamp</h2>
        <div>
          {QUESTIONS.map(({ q, a }, i) => (
            <details key={q} open={i === 0}>
              <summary>{q}</summary>
              <p>{a}</p>
            </details>
          ))}
        </div>
      </div>
    </section>
  );
}
