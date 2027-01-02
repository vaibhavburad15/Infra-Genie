import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { AuthProvider } from '@/context/AuthContext';
import { useAuth } from '@/context/useAuth';
import { useTheme } from '@/theme';
import LoginPage from '@/pages/LoginPage';
import RegisterPage from '@/pages/RegisterPage';
import LandingPage from '@/pages/LandingPage';
import Sidebar from '@/components/Sidebar';
import Header from '@/components/Header';
import DashboardPage from '@/pages/DashboardPage';
import ProjectsPage from '@/pages/ProjectsPage';
import PipelinesPage from '@/pages/PipelinesPage';
import DeploymentsPage from '@/pages/DeploymentsPage';
import DeploymentReviewPage from '@/pages/DeploymentReviewPage';
import DeploymentResultsPage from '@/pages/DeploymentResultsPage';
import AgentsPage from '@/pages/AgentsPage';
import MonitoringPage from '@/pages/MonitoringPage';
import InsightsPage from '@/pages/InsightsPage';
import SecurityPage from '@/pages/SecurityPage';
import CostPage from '@/pages/CostPage';
import ReportsPage from '@/pages/ReportsPage';
import SettingsPage from '@/pages/SettingsPage';
import CloudAccountsPage from '@/pages/CloudAccountsPage';
import AnsiblePage from '@/pages/AnsiblePage';

type Page = 'dashboard' | 'projects' | 'deployments' | 'ansible' | 'agents' | 'monitoring' | 'insights' | 'pipelines' | 'security' | 'cost' | 'reports' | 'settings' | 'cloud-accounts';

/** Sub-page state for pages that need a selected-item context. */
type SubPageState =
  | { page: 'deployment-review' | 'deployment-results'; deploymentId: string; projectName?: string }
  | { page: 'project-monitoring'; projectId: string; projectName?: string }
  | { page: 'report'; reportId: string }
  | { page: 'cost-detail'; deploymentId: string };

const pageMeta: Record<Page, { title: string }> = {
  dashboard: { title: 'Overview' },
  projects: { title: 'Projects' },
  pipelines: { title: 'Pipelines' },
  deployments: { title: 'Deployments' },
  ansible: { title: 'Ansible' },
  agents: { title: 'AI Agents' },
  monitoring: { title: 'Monitoring' },
  security: { title: 'Security' },
  cost: { title: 'Cost Intelligence' },
  insights: { title: 'AI Insights' },
  reports: { title: 'Reports' },
  settings: { title: 'Settings' },
  'cloud-accounts': { title: 'Cloud Accounts' },
};

// ── URL ⇄ workspace state ────────────────────────────────────────────────────
// Signed-in URLs look like /workspace/<orgId>/<tab>, with deployment sub-pages
// at /workspace/<orgId>/deployments/<deploymentId>/(review|results) and one
// project's monitoring at /workspace/<orgId>/monitoring/<projectId>, and one
// report at /workspace/<orgId>/reports/<reportId>. A deployment's cost is at
// /workspace/<orgId>/cost/<deploymentId>.

/** URL segment for each page; the dashboard shows as "overview" to match its label. */
const pageSlug: Record<Page, string> = {
  dashboard: 'overview',
  projects: 'projects',
  pipelines: 'pipelines',
  deployments: 'deployments',
  ansible: 'ansible',
  agents: 'agents',
  monitoring: 'monitoring',
  security: 'security',
  cost: 'cost',
  insights: 'insights',
  reports: 'reports',
  settings: 'settings',
  'cloud-accounts': 'cloud-accounts',
};

const slugToPage = Object.fromEntries(
  Object.entries(pageSlug).map(([page, slug]) => [slug, page as Page]),
) as Record<string, Page>;

const WORKSPACE_PREFIX = '/workspace/';

function buildWorkspacePath(workspaceId: string, page: Page, subPage: SubPageState | null): string {
  const base = `${WORKSPACE_PREFIX}${encodeURIComponent(workspaceId)}`;
  if (subPage?.page === 'project-monitoring') {
    return `${base}/${pageSlug.monitoring}/${encodeURIComponent(subPage.projectId)}`;
  }
  if (subPage?.page === 'report') {
    return `${base}/${pageSlug.reports}/${encodeURIComponent(subPage.reportId)}`;
  }
  if (subPage?.page === 'cost-detail') {
    return `${base}/${pageSlug.cost}/${encodeURIComponent(subPage.deploymentId)}`;
  }
  if (subPage) {
    const action = subPage.page === 'deployment-results' ? 'results' : 'review';
    return `${base}/${pageSlug.deployments}/${encodeURIComponent(subPage.deploymentId)}/${action}`;
  }
  return `${base}/${pageSlug[page]}`;
}

/** Reads the page and sub-page from the URL; anything unrecognised lands on the overview. */
function parseWorkspacePath(pathname: string): { page: Page; subPage: SubPageState | null } {
  const fallback = { page: 'dashboard' as Page, subPage: null };
  if (!pathname.startsWith(WORKSPACE_PREFIX)) return fallback;

  // ['<orgId>', '<tab>', '<deploymentId, projectId or reportId>?', '<action>?']
  const [, tab, deploymentId, action] = pathname.slice(WORKSPACE_PREFIX.length).split('/');
  const page = slugToPage[tab ?? ''];
  if (!page) return fallback;

  if (page === 'deployments' && deploymentId && (action === 'review' || action === 'results')) {
    return {
      page,
      subPage: {
        page: action === 'results' ? 'deployment-results' : 'deployment-review',
        deploymentId: decodeURIComponent(deploymentId),
      },
    };
  }
  if (page === 'monitoring' && deploymentId) {
    return { page, subPage: { page: 'project-monitoring', projectId: decodeURIComponent(deploymentId) } };
  }
  if (page === 'cost' && deploymentId) {
    return { page, subPage: { page: 'cost-detail', deploymentId: decodeURIComponent(deploymentId) } };
  }
  if (page === 'reports' && deploymentId) {
    return { page, subPage: { page: 'report', reportId: decodeURIComponent(deploymentId) } };
  }
  return { page, subPage: null };
}

function AuthGate() {
  const { user, isLoading } = useAuth();
  const theme = useTheme();

  // Dark mode covers the signed-in workspace only; public pages have their own look.
  useLayoutEffect(() => {
    const inWorkspace = !!user || (isLoading && window.location.pathname.startsWith(WORKSPACE_PREFIX));
    document.documentElement.classList.toggle('dark', theme === 'dark' && inWorkspace);
  }, [theme, user, isLoading]);

  const getRouteFromPath = () => {
    const path = window.location.pathname;
    if (['/login', '/signin', '/sign-in'].includes(path)) return 'login';
    if (['/register', '/signup', '/sign-up'].includes(path)) return 'register';
    if (path === '/') return 'landing';
    return 'login';
  };
  const getAuthViewFromPath = () =>
    getRouteFromPath() === 'register'
      ? 'register'
      : 'login';
  const [publicRoute, setPublicRoute] = useState<'landing' | 'login' | 'register'>(getRouteFromPath);
  const [authView, setAuthView] = useState<'login' | 'register'>(getAuthViewFromPath);

  useEffect(() => {
    const syncPublicRoute = () => {
      const route = getRouteFromPath();
      setPublicRoute(route);
      if (route !== 'landing') setAuthView(route);
    };
    window.addEventListener('popstate', syncPublicRoute);
    return () => window.removeEventListener('popstate', syncPublicRoute);
  }, []);

  const showLogin = () => {
    window.history.pushState(null, '', '/login');
    setPublicRoute('login');
    setAuthView('login');
  };

  const showRegister = () => {
    window.history.pushState(null, '', '/register');
    setPublicRoute('register');
    setAuthView('register');
  };

  // After sign-out, leave the workspace URL behind so the address bar says /login.
  useEffect(() => {
    if (isLoading || user) return;
    if (window.location.pathname.startsWith(WORKSPACE_PREFIX)) {
      window.history.replaceState(null, '', '/login');
      setPublicRoute('login');
      setAuthView('login');
    }
  }, [user, isLoading]);

  if (isLoading) {
    return (
      <div className="flex h-screen w-full items-center justify-center bg-canvas">
        <p className="text-sm text-gray-500">Loading…</p>
      </div>
    );
  }

  if (!user) {
    if (publicRoute === 'landing') {
      return <LandingPage />;
    }

    return authView === 'login' ? (
      <LoginPage onSwitchToRegister={showRegister} />
    ) : (
      <RegisterPage onSwitchToLogin={showLogin} />
    );
  }

  return <Dashboard workspaceId={user.current_org_id || 'personal'} />;
}

function Dashboard({ workspaceId }: { workspaceId: string }) {
  // Start on whatever tab the URL names, so reloads and shared links keep their place.
  const [activePage, setActivePage] = useState<Page>(() => parseWorkspacePath(window.location.pathname).page);
  const [subPage, setSubPage] = useState<SubPageState | null>(() => parseWorkspacePath(window.location.pathname).subPage);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const mainRef = useRef<HTMLElement>(null);

  /** Navigate to the deployment review sub-page. */
  const openDeploymentReview = (deploymentId: string, projectName?: string) => {
    setSubPage({ page: 'deployment-review', deploymentId, projectName });
    setActivePage('deployments');
  };

  /** Navigate to the deployment results sub-page. */
  const openDeploymentResults = (deploymentId: string) => {
    setSubPage({ page: 'deployment-results', deploymentId });
    setActivePage('deployments');
  };

  /** Navigate to the live monitoring of one project. */
  const openProjectMonitoring = (projectId: string, projectName: string) => {
    setSubPage({ page: 'project-monitoring', projectId, projectName });
    setActivePage('monitoring');
  };

  const overview = <DashboardPage onMonitor={openProjectMonitoring} onDeploy={() => handleNavigate('deployments')} />;

  /** Close sub-page and return to the parent page. */
  const closeSubPage = () => setSubPage(null);

  // Clear sub-page whenever the user navigates to a different top-level page.
  const handleNavigate = (page: Page) => {
    setSubPage(null);
    setActivePage(page);
    setMobileNavOpen(false);
  };

  // Keep the address bar in step with the workspace and the open tab. The first
  // sync replaces the entry (e.g. /login) so Back doesn't return to the login URL.
  const hasSyncedUrl = useRef(false);
  useEffect(() => {
    const path = buildWorkspacePath(workspaceId, activePage, subPage);
    if (window.location.pathname !== path) {
      if (hasSyncedUrl.current) window.history.pushState(null, '', path);
      else window.history.replaceState(null, '', path);
    }
    hasSyncedUrl.current = true;
  }, [workspaceId, activePage, subPage]);

  // Browser Back/Forward moves between tabs.
  useEffect(() => {
    const onPopState = () => {
      const { page, subPage: sub } = parseWorkspacePath(window.location.pathname);
      // Back to a public URL (e.g. /login) while signed in: stay in the workspace.
      if (!window.location.pathname.startsWith(WORKSPACE_PREFIX)) {
        window.history.replaceState(null, '', buildWorkspacePath(workspaceId, page, sub));
      }
      setActivePage(page);
      setSubPage(sub);
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, [workspaceId]);

  // Each page starts at the top of the shared scroll region.
  useEffect(() => {
    mainRef.current?.scrollTo({ top: 0 });
  }, [activePage, subPage]);

  const crumbs = subPage?.page === 'project-monitoring'
    ? [pageMeta.monitoring.title, subPage.projectName ?? 'Project']
    : subPage?.page === 'cost-detail'
    ? [pageMeta.cost.title, 'Cost by service']
    : subPage?.page === 'report'
    ? [pageMeta.reports.title, 'Report']
    : subPage
    ? [
        pageMeta.deployments.title,
        subPage.page === 'deployment-results' ? 'Deployment Results' : 'Review Deployment',
      ]
    : [pageMeta[activePage].title];

  const renderPage = () => {
    // Sub-page takes priority over the normal page render.
    if (subPage?.page === 'deployment-review') {
      return (
        <DeploymentReviewPage
          deploymentId={subPage.deploymentId}
          projectName={subPage.projectName}
          onBack={closeSubPage}
          onViewResults={openDeploymentResults}
        />
      );
    }

    if (subPage?.page === 'deployment-results') {
      return (
        <DeploymentResultsPage
          deploymentId={subPage.deploymentId}
          onBack={closeSubPage}
        />
      );
    }

    switch (activePage) {
      case 'dashboard': return overview;
      case 'projects': return <ProjectsPage />;
      case 'pipelines': return <PipelinesPage onViewResults={openDeploymentResults} />;
      case 'deployments':
        return (
          <DeploymentsPage
            onReviewDeployment={openDeploymentReview}
            onViewResults={openDeploymentResults}
          />
        );
      case 'ansible': return <AnsiblePage />;
      case 'agents': return <AgentsPage />;
      case 'monitoring': return (
        <MonitoringPage
          projectId={subPage?.page === 'project-monitoring' ? subPage.projectId : undefined}
          projectName={subPage?.page === 'project-monitoring' ? subPage.projectName : undefined}
          onOpen={openProjectMonitoring}
          onBack={closeSubPage}
        />
      );
      case 'security': return <SecurityPage />;
      case 'cost': return (
        <CostPage
          deploymentId={subPage?.page === 'cost-detail' ? subPage.deploymentId : undefined}
          onOpen={(deploymentId) => setSubPage({ page: 'cost-detail', deploymentId })}
          onBack={closeSubPage}
          onViewResults={openDeploymentResults}
        />
      );
      case 'insights': return <InsightsPage onNavigate={handleNavigate} onViewResults={openDeploymentResults} />;
      case 'reports': return (
        <ReportsPage
          reportId={subPage?.page === 'report' ? subPage.reportId : undefined}
          onOpen={(reportId) => setSubPage({ page: 'report', reportId })}
          onBack={closeSubPage}
          onMonitor={openProjectMonitoring}
          onViewDeployment={openDeploymentResults}
          onDeploy={() => handleNavigate('deployments')}
        />
      );
      case 'settings': return <SettingsPage />;
      case 'cloud-accounts': return <CloudAccountsPage />;
      default: return overview;
    }
  };

  return (
    <div className="flex h-dvh w-full overflow-hidden bg-canvas text-gray-800">
      <Sidebar
        activePage={activePage}
        onNavigate={handleNavigate}
        isOpen={sidebarOpen}
        onToggle={() => setSidebarOpen((v) => !v)}
        mobileOpen={mobileNavOpen}
        onMobileClose={() => setMobileNavOpen(false)}
      />
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <Header
          crumbs={crumbs}
          onNavigate={handleNavigate}
          onOpenMobileNav={() => setMobileNavOpen(true)}
        />
        {/* The single, intentional scroll region for page content. */}
        <main ref={mainRef} className="relative min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden">
          {renderPage()}
        </main>
      </div>
    </div>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <AuthGate />
    </AuthProvider>
  );
}

