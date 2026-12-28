import { useEffect, useRef, useState, type FormEvent } from 'react';
import { flushSync } from 'react-dom';
import stamp from '../art/stamp.webp';
import { DEPLOY_STAGES, SAMPLE_PLAN } from '../content';
import TornEdge from './TornEdge';

const LAST = DEPLOY_STAGES.length - 1;
const TOTAL = SAMPLE_PLAN.reduce((sum, r) => sum + r.monthly, 0);

/** A working mock of the approval step. Nothing is sent anywhere. */
export default function SamplePlan() {
  const [agreed, setAgreed] = useState(false);
  const [signed, setSigned] = useState(false);
  const [stage, setStage] = useState(0);
  const checkbox = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!signed) return;
    const timers = DEPLOY_STAGES.slice(1).map((s, i) => window.setTimeout(() => setStage(i + 1), s.after));
    return () => timers.forEach(clearTimeout);
  }, [signed]);

  const approve = (e: FormEvent) => {
    e.preventDefault();
    if (agreed) setSigned(true);
  };

  const startOver = () => {
    flushSync(() => {
      setSigned(false);
      setAgreed(false);
      setStage(0);
    });
    checkbox.current?.focus();
  };

  const live = stage === LAST;

  return (
    <section className="plan" id="plan">
      <TornEdge side="top" color="navy" seed={4998} />
      <div className="wrap">
        <div className="say">
          <h2>Nothing happens until you sign.</h2>
          <p>
            Before anything is created, you see the full Terraform plan and roughly what it will cost each month. Right
            before it runs, the plan is checked again. If anything has changed since you read it, you’re asked again.
          </p>
          <p>Go on, approve this one. It’s only a sample.</p>
          <ol className="stages">
            {DEPLOY_STAGES.map((s, i) => (
              <li key={s.label} className={i < stage || live ? 'done' : i === stage ? 'now' : undefined}>
                {s.label}
              </li>
            ))}
          </ol>
          <span className="sr-only" role="status">
            {signed ? DEPLOY_STAGES[stage].label : ''}
          </span>
        </div>
        <form className={signed ? 'sheet signed' : 'sheet'} onSubmit={approve}>
          <header>
            <b>Terraform plan</b>
            <span>Sample project, scalable profile</span>
          </header>
          <ul>
            {SAMPLE_PLAN.map((r) => (
              <li key={r.resource}>
                <code>{r.resource}</code>
                <span>{r.note}</span>
                <b>${r.monthly}</b>
              </li>
            ))}
          </ul>
          <p className="sum">
            <span>
              Estimated each month
              <small>Sample figures. Yours come from your own project.</small>
            </span>
            <b>${TOTAL}</b>
          </p>
          <label>
            <input
              ref={checkbox}
              type="checkbox"
              name="agree"
              checked={agreed}
              disabled={signed}
              onChange={(e) => setAgreed(e.target.checked)}
            />
            I’ve read this plan and I approve these changes.
          </label>
          <div className="sign">
            <button type="submit" className="cta" disabled={!agreed || signed}>
              {live ? 'It’s live' : signed ? 'Deploying' : 'Approve and deploy'}
            </button>
            {live && (
              <button type="button" className="link" onClick={startOver}>
                Start over
              </button>
            )}
          </div>
          <div className="mark" aria-hidden="true">
            Approved
          </div>
          <img className="stamp" src={stamp} alt="" width={900} height={1100} />
        </form>
      </div>
      <TornEdge side="bottom" color="navy" seed={5975} />
    </section>
  );
}
