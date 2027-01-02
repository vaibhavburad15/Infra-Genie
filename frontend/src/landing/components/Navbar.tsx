import { useEffect, useRef, useState } from 'react';
import { LOGIN_URL, REGISTER_URL } from '../lib/navigation';
import AppLink from './AppLink';

const LINKS = [
  { label: 'What it writes', href: '#agents' },
  { label: 'The plan', href: '#plan' },
  { label: 'Where it runs', href: '#runs' },
  { label: 'Questions', href: '#questions' },
];

export default function Navbar() {
  const [open, setOpen] = useState(false);
  const [solid, setSolid] = useState(false);
  const [away, setAway] = useState(false);
  const lastY = useRef(0);

  // Hide on the way down, return on the way up.
  useEffect(() => {
    const onScroll = () => {
      const y = window.scrollY;
      setSolid(y > window.innerHeight * 0.15 || (window.innerWidth <= 1400 && y > 20));
      if (Math.abs(y - lastY.current) > 6) {
        setAway(y > lastY.current && y > window.innerHeight * 0.4);
        lastY.current = y;
      }
    };
    onScroll();
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll);
    return () => {
      window.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onScroll);
    };
  }, []);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false);
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open]);

  const close = () => setOpen(false);

  return (
    <header className={['nav', (solid || open) && 'solid', away && !open && 'away'].filter(Boolean).join(' ')}>
      <a className="logo" href="#top" aria-label="Infra Genie, home">
        <img src="/logo.png" alt="" width={900} height={380} />
      </a>
      <nav id="landing-menu" className={open ? 'open' : undefined} aria-label="Main">
        {LINKS.map((l) => (
          <a key={l.href} href={l.href} onClick={close}>
            {l.label}
          </a>
        ))}
        <AppLink href={LOGIN_URL}>Sign in</AppLink>
      </nav>
      <AppLink className="cta small" href={REGISTER_URL}>
        Start a project
      </AppLink>
      <button
        type="button"
        className="burger"
        aria-expanded={open}
        aria-controls="landing-menu"
        aria-label="Menu"
        onClick={() => setOpen((v) => !v)}
      >
        <i />
        <i />
      </button>
    </header>
  );
}
