export const LOGIN_URL = '/login';
export const REGISTER_URL = '/register';

/** Client-side navigation; AuthGate (App.tsx) listens for popstate. */
export function navigateTo(path: string) {
  window.history.pushState(null, '', path);
  window.scrollTo({ top: 0, behavior: 'instant' });
  window.dispatchEvent(new PopStateEvent('popstate'));
}
