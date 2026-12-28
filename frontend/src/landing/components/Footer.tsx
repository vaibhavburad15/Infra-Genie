import lamp from '../art/lamp.webp';
import { LOGIN_URL, REGISTER_URL } from '../lib/navigation';
import AppLink from './AppLink';
import TornEdge from './TornEdge';

const LINKS = [
  { label: 'What it writes', href: '#agents' },
  { label: 'The plan', href: '#plan' },
  { label: 'How it works', href: '#how' },
  { label: 'Security', href: '#keys' },
  { label: 'Where it runs', href: '#runs' },
  { label: 'Questions', href: '#questions' },
];

export default function Footer() {
  return (
    <footer className="end">
      <TornEdge side="top" color="navy" seed={8906} />
      <div className="wrap">
        <div className="ask">
          <h2>So, what will you deploy?</h2>
          <p>Bring a repo. See the plan. Decide after that.</p>
          <p className="acts">
            <AppLink className="cta" href={REGISTER_URL}>
              Start a project
            </AppLink>
            <AppLink className="link" href={LOGIN_URL}>
              Sign in
            </AppLink>
          </p>
        </div>
        <img src={lamp} alt="" width={1500} height={1000} loading="lazy" />
        <nav aria-label="Footer">
          {LINKS.map((l) => (
            <a key={l.href} href={l.href}>
              {l.label}
            </a>
          ))}
        </nav>
      </div>
      <p className="word">
        <span>Infra</span> <span>Genie</span>
      </p>
    </footer>
  );
}
