import { useState, useEffect, useRef } from 'react';
import {
  Search, LayoutDashboard, Boxes, GitBranch, Rocket,
  Bot, LineChart, ShieldCheck, DollarSign, Sparkles, FileText,
  Settings, ArrowRight, CornerDownLeft, X, User, Terminal,
} from 'lucide-react';

export interface CommandItem {
  id: string;
  title: string;
  subtitle: string;
  category: 'Pages' | 'Quick Actions';
  icon: any;
  action: () => void;
  keywords?: string[];
}

export default function CommandPalette({
  isOpen,
  onClose,
  onNavigate,
}: {
  isOpen: boolean;
  onClose: () => void;
  onNavigate: (page: string) => void;
}) {
  const [query, setQuery] = useState('');
  const [selectedIndex, setSelectedIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  const items: CommandItem[] = [
    {
      id: 'dashboard',
      title: 'Dashboard',
      subtitle: 'Infrastructure overview and real-time status',
      category: 'Pages',
      icon: LayoutDashboard,
      action: () => { onNavigate('dashboard'); onClose(); },
      keywords: ['overview', 'home', 'main', 'status'],
    },
    {
      id: 'projects',
      title: 'Projects',
      subtitle: 'Manage your cloud projects and services',
      category: 'Pages',
      icon: Boxes,
      action: () => { onNavigate('projects'); onClose(); },
      keywords: ['apps', 'services', 'cloud'],
    },
    {
      id: 'pipelines',
      title: 'Pipelines',
      subtitle: 'CI/CD pipeline management and history',
      category: 'Pages',
      icon: GitBranch,
      action: () => { onNavigate('pipelines'); onClose(); },
      keywords: ['cicd', 'builds', 'github', 'actions'],
    },
    {
      id: 'deployments',
      title: 'Deployments',
      subtitle: 'Deployment pipelines and release history',
      category: 'Pages',
      icon: Rocket,
      action: () => { onNavigate('deployments'); onClose(); },
      keywords: ['releases', 'deploy', 'prod', 'staging'],
    },
    {
      id: 'ansible',
      title: 'Ansible',
      subtitle: 'Server configuration, playbooks and run history',
      category: 'Pages',
      icon: Terminal,
      action: () => { onNavigate('ansible'); onClose(); },
      keywords: ['servers', 'ec2', 'playbooks', 'inventory', 'configuration'],
    },
    {
      id: 'agents',
      title: 'AI Agents',
      subtitle: 'Autonomous infrastructure management agents',
      category: 'Pages',
      icon: Bot,
      action: () => { onNavigate('agents'); onClose(); },
      keywords: ['bot', 'automation', 'genie', 'ai'],
    },
    {
      id: 'monitoring',
      title: 'Monitoring',
      subtitle: 'Real-time metrics, health, and alerting',
      category: 'Pages',
      icon: LineChart,
      action: () => { onNavigate('monitoring'); onClose(); },
      keywords: ['metrics', 'cpu', 'memory', 'alerts', 'logs'],
    },
    {
      id: 'security',
      title: 'Security',
      subtitle: 'Open ports, exposed databases and project checklists',
      category: 'Pages',
      icon: ShieldCheck,
      action: () => { onNavigate('security'); onClose(); },
      keywords: ['scan', 'ports', 'firewall', 'risks', 'checklist'],
    },
    {
      id: 'cost',
      title: 'Cost Intelligence',
      subtitle: 'Estimated monthly cost and leftover AWS resources',
      category: 'Pages',
      icon: DollarSign,
      action: () => { onNavigate('cost'); onClose(); },
      keywords: ['spend', 'budget', 'billing', 'cloud cost'],
    },
    {
      id: 'insights',
      title: 'AI Insights',
      subtitle: 'What to do next, and why deployments failed',
      category: 'Pages',
      icon: Sparkles,
      action: () => { onNavigate('insights'); onClose(); },
      keywords: ['recommendations', 'errors', 'failures', 'next steps', 'fix'],
    },
    {
      id: 'reports',
      title: 'Reports',
      subtitle: 'Generate and download infrastructure reports',
      category: 'Pages',
      icon: FileText,
      action: () => { onNavigate('reports'); onClose(); },
      keywords: ['pdf', 'export', 'audit', 'summary'],
    },
    {
      id: 'settings',
      title: 'Settings',
      subtitle: 'Manage your account, organizations, and preferences',
      category: 'Pages',
      icon: Settings,
      action: () => { onNavigate('settings'); onClose(); },
      keywords: ['account', 'profile', 'org', 'users', 'billing'],
    },
    {
      id: 'action-profile',
      title: 'View Account Profile',
      subtitle: 'Go directly to user settings and organization options',
      category: 'Quick Actions',
      icon: User,
      action: () => { onNavigate('settings'); onClose(); },
      keywords: ['user', 'profile', 'me'],
    },
  ];

  const filteredItems = items.filter((item) => {
    if (!query.trim()) return true;
    const q = query.toLowerCase().trim();
    const matchTitle = item.title.toLowerCase().includes(q);
    const matchSub = item.subtitle.toLowerCase().includes(q);
    const matchKw = item.keywords?.some((k) => k.toLowerCase().includes(q));
    return matchTitle || matchSub || matchKw;
  });

  // Focus input when opened
  useEffect(() => {
    if (isOpen) {
      setQuery('');
      setSelectedIndex(0);
      setTimeout(() => inputRef.current?.focus(), 50);
    }
  }, [isOpen]);

  // Keep selected index in bounds when filtered items change
  useEffect(() => {
    setSelectedIndex(0);
  }, [query]);

  // Handle keyboard navigation inside modal
  useEffect(() => {
    if (!isOpen) return;

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSelectedIndex((prev) => (filteredItems.length ? (prev + 1) % filteredItems.length : 0));
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSelectedIndex((prev) => (filteredItems.length ? (prev - 1 + filteredItems.length) % filteredItems.length : 0));
      } else if (e.key === 'Enter') {
        e.preventDefault();
        if (filteredItems[selectedIndex]) {
          filteredItems[selectedIndex].action();
        }
      } else if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, filteredItems, selectedIndex, onClose]);

  // Scroll active item into view
  useEffect(() => {
    if (!listRef.current) return;
    const activeEl = listRef.current.querySelector(`[data-index="${selectedIndex}"]`);
    if (activeEl) {
      activeEl.scrollIntoView({ block: 'nearest' });
    }
  }, [selectedIndex]);

  if (!isOpen) return null;

  return (
    <div className="fixed inset-0 bg-gray-900/40 backdrop-blur-xs z-50 flex items-start justify-center pt-16 sm:pt-24 px-4 animate-in fade-in duration-150">
      {/* Backdrop overlay */}
      <div className="fixed inset-0" onClick={onClose} />

      {/* Modal dialog */}
      <div className="relative w-full max-w-xl bg-white rounded-xl shadow-2xl border border-gray-200/90 overflow-hidden z-10 animate-in zoom-in-95 duration-150">
        {/* Search input bar */}
        <div className="flex items-center gap-3 px-4.5 py-3.5 border-b border-gray-100 bg-white">
          <Search size={18} className="text-gray-400 flex-shrink-0" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Type a command or search pages..."
            className="flex-1 bg-transparent text-sm text-gray-800 placeholder-gray-400 focus:outline-none"
          />
          {query ? (
            <button
              onClick={() => setQuery('')}
              className="p-1 text-gray-400 hover:text-gray-600 rounded-md hover:bg-gray-100"
            >
              <X size={15} />
            </button>
          ) : (
            <kbd className="px-1.5 py-0.5 text-[10px] font-mono text-gray-400 bg-gray-100 rounded border border-gray-200">
              ESC
            </kbd>
          )}
        </div>

        {/* Results list */}
        <div ref={listRef} className="max-h-80 overflow-y-auto p-2 space-y-1">
          {filteredItems.length === 0 ? (
            <div className="py-10 text-center text-gray-400 text-sm">
              No results found for &ldquo;<span className="text-gray-600 font-medium">{query}</span>&rdquo;
            </div>
          ) : (
            filteredItems.map((item, idx) => {
              const Icon = item.icon;
              const isSelected = idx === selectedIndex;
              return (
                <div
                  key={item.id}
                  data-index={idx}
                  onClick={() => item.action()}
                  onMouseEnter={() => setSelectedIndex(idx)}
                  className={`
                    flex items-center justify-between px-3.5 py-2.5 rounded-xl cursor-pointer
                    transition-all duration-100
                    ${isSelected
                      ? 'bg-primary text-white shadow-sm shadow-primary/20'
                      : 'text-gray-700 hover:bg-gray-100/80'
                    }
                  `}
                >
                  <div className="flex items-center gap-3 min-w-0">
                    <div
                      className={`
                        w-8 h-8 rounded-lg flex items-center justify-center flex-shrink-0
                        ${isSelected ? 'bg-white/15 text-white' : 'bg-gray-100 text-gray-600'}
                      `}
                    >
                      <Icon size={16} />
                    </div>
                    <div className="min-w-0">
                      <p className={`text-[13.5px] font-semibold leading-snug truncate ${isSelected ? 'text-white' : 'text-gray-900'}`}>
                        {item.title}
                      </p>
                      <p className={`text-[11.5px] leading-snug truncate ${isSelected ? 'text-blue-100' : 'text-gray-400'}`}>
                        {item.subtitle}
                      </p>
                    </div>
                  </div>

                  <div className="flex items-center gap-2 flex-shrink-0 ml-3">
                    {item.category === 'Quick Actions' && (
                      <span className={`text-[10px] font-semibold px-2 py-0.5 rounded-full ${isSelected ? 'bg-white/20 text-white' : 'bg-gray-100 text-gray-500'}`}>
                        Action
                      </span>
                    )}
                    <CornerDownLeft size={13} className={isSelected ? 'text-white/80' : 'text-gray-300'} />
                  </div>
                </div>
              );
            })
          )}
        </div>

        {/* Footer shortcuts info */}
        <div className="px-4 py-2.5 bg-gray-50 border-t border-gray-100 flex items-center justify-between text-[11px] text-gray-400">
          <div className="flex items-center gap-3">
            <span className="flex items-center gap-1">
              <kbd className="px-1.5 py-0.5 text-[9.5px] font-mono text-gray-500 bg-white rounded border border-gray-200 shadow-2xs">↑↓</kbd> navigate
            </span>
            <span className="flex items-center gap-1">
              <kbd className="px-1.5 py-0.5 text-[9.5px] font-mono text-gray-500 bg-white rounded border border-gray-200 shadow-2xs">↵</kbd> select
            </span>
          </div>
          <div className="flex items-center gap-1">
            <span>InfraGenie Command Palette</span>
          </div>
        </div>
      </div>
    </div>
  );
}
