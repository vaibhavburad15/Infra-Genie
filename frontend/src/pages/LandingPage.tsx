import { useEffect } from 'react';
import '@/landing/landing.css';
import Agents from '@/landing/components/Agents';
import Footer from '@/landing/components/Footer';
import Hero from '@/landing/components/Hero';
import HowItWorks from '@/landing/components/HowItWorks';
import Keys from '@/landing/components/Keys';
import Navbar from '@/landing/components/Navbar';
import Questions from '@/landing/components/Questions';
import Runs from '@/landing/components/Runs';
import SamplePlan from '@/landing/components/SamplePlan';
import Wishes from '@/landing/components/Wishes';
import { useReducedMotion } from '@/landing/lib/useReducedMotion';
import { LiveContext } from '@/landing/lib/useScrollScene';

export default function LandingPage() {
  const live = !useReducedMotion();

  // The page renders after load, so the browser can't honour a #section link itself.
  useEffect(() => {
    const id = window.location.hash.slice(1);
    if (!id) return;
    const frame = requestAnimationFrame(() => document.getElementById(id)?.scrollIntoView({ behavior: 'instant' }));
    return () => cancelAnimationFrame(frame);
  }, []);

  return (
    // Remount when the motion preference changes, so no scroll-driven styles are left behind.
    <LiveContext value={live} key={live ? 'live' : 'still'}>
      <div className={live ? 'ig-landing live' : 'ig-landing'}>
        <a className="skip" href="#main">
          Skip to content
        </a>
        <Navbar />
        <main id="main">
          <Hero />
          <Wishes />
          <Agents />
          <SamplePlan />
          <HowItWorks />
          <Keys />
          <Runs />
          <Questions />
        </main>
        <Footer />
      </div>
    </LiveContext>
  );
}
