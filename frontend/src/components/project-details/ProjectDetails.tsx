/** Section menu and content of the project details drawer. */
import type { DeploymentPlan, Project } from '@/api';
import {
  ArchitectureIcon, CostIcon, DockerIcon, GitHubActionsIcon, KubernetesIcon, LiveIcon, OverviewIcon, PrometheusIcon,
  SecurityIcon, ServicesIcon, TerraformIcon, type IconComponent,
} from '@/components/BrandIcons';
import ArchitectureDiagram from '@/components/ArchitectureDiagram';
import { ProjectCIPipelines } from '@/components/ContinuousDeployment';
import ProjectMonitor from '@/components/monitoring/ProjectMonitor';
import { asText, isObject, toObject, unavailableReason } from './parse';
import { CopyButton, CodeBlock, Disclosure, Markdown, Note } from './shared';
import { SECTION_TONE, type DetailSection, CostView, DockerView, KubernetesView, MonitoringView, OverviewView, SecurityView, ServicesView, TerraformView } from './views';

export type { DetailSection };

const SECTIONS: { key: DetailSection; group: string; label: string; title: string; about: string; icon: IconComponent }[] = [
  { key: 'analysis', group: 'Your project', label: 'Overview', title: 'Project overview', about: 'What Infra Genie learned from reading your code.', icon: OverviewIcon },
  { key: 'discovered_apps', group: 'Your project', label: 'Services', title: 'Services', about: 'The separate parts that make up your application.', icon: ServicesIcon },
  { key: 'architecture', group: 'Your project', label: 'Architecture', title: 'Architecture', about: 'How the parts of your application work together.', icon: ArchitectureIcon },
  { key: 'live', group: 'Your project', label: 'Live monitoring', title: 'Live monitoring', about: 'How your deployed app is doing right now.', icon: LiveIcon },
  { key: 'docker', group: 'Deployment files', label: 'Docker', title: 'Docker', about: 'Packages your app so it runs the same way everywhere.', icon: DockerIcon },
  { key: 'terraform', group: 'Deployment files', label: 'Terraform', title: 'Terraform', about: 'The AWS infrastructure your app needs, written as code.', icon: TerraformIcon },
  { key: 'kubernetes', group: 'Deployment files', label: 'Kubernetes', title: 'Kubernetes', about: 'Files for running your app on a Kubernetes cluster.', icon: KubernetesIcon },
  { key: 'cicd', group: 'Deployment files', label: 'CI/CD', title: 'CI/CD', about: 'Deploys new versions automatically when your code changes.', icon: GitHubActionsIcon },
  { key: 'monitoring', group: 'Recommendations', label: 'Monitoring setup', title: 'Monitoring setup', about: 'Suggested alerts and tools for your own monitoring.', icon: PrometheusIcon },
  { key: 'security', group: 'Recommendations', label: 'Security', title: 'Security', about: 'Steps that help protect your app and its data.', icon: SecurityIcon },
  { key: 'cost_estimate', group: 'Recommendations', label: 'Cost', title: 'Cost estimate', about: 'What running this on AWS might cost.', icon: CostIcon },
];

function hasSection(plan: DeploymentPlan, key: DetailSection) {
  if (key === 'analysis' || key === 'cicd' || key === 'live') return true;
  if (key === 'discovered_apps') return !!plan.discovered_apps?.length;
  return !!plan[key];
}

export function ProjectDetailsNav({ plan, section, onOpen }: {
  plan: DeploymentPlan; section: DetailSection; onOpen: (section: DetailSection) => void;
}) {
  const available = SECTIONS.filter((s) => hasSection(plan, s.key));
  const groups = [...new Set(available.map((s) => s.group))];
  return (
    <>
      <div className="shrink-0 border-b border-gray-100 px-5 py-3 md:hidden">
        <label className="label" htmlFor="project-section">Section</label>
        <select id="project-section" className="input" value={section} onChange={(e) => onOpen(e.target.value as DetailSection)}>
          {groups.map((g) => (
            <optgroup key={g} label={g}>
              {available.filter((s) => s.group === g).map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
            </optgroup>
          ))}
        </select>
      </div>
      <nav aria-label="Project details" className="hidden w-52 shrink-0 space-y-4 overflow-y-auto border-r border-gray-200 px-3 py-4 md:block">
        {groups.map((g) => (
          <div key={g} className={SECTION_TONE[available.find((s) => s.group === g)!.key]}>
            <p className="px-3 pb-1 text-xs font-semibold text-(--tone)">{g}</p>
            {available.filter((s) => s.group === g).map(({ key, label, icon: Icon }) => (
              <button
                key={key}
                type="button"
                aria-current={section === key ? 'page' : undefined}
                onClick={() => onOpen(key)}
                className={`flex w-full items-center gap-2.5 rounded-lg px-3 py-1.5 text-left text-sm transition-colors ${
                  section === key ? 'bg-(--tone-bg) font-medium text-(--tone)' : 'text-gray-600 hover:bg-gray-50 hover:text-gray-800'
                }`}
              >
                <Icon size={18} className="shrink-0" />{label}
              </button>
            ))}
          </div>
        ))}
      </nav>
    </>
  );
}

function SectionBody({ project, plan, section, onOpen }: {
  project: Project; plan: DeploymentPlan; section: DetailSection; onOpen: (section: DetailSection) => void;
}) {
  if (section === 'analysis') {
    const analysis = plan.analysis ?? project.analysis_result;
    // Rows analysed before the schema change keep the statistics on the project.
    return <OverviewView description={project.description} plan={plan} analysis={analysis} stats={analysis?.static ?? project.detailed_analysis} onOpen={onOpen} />;
  }
  if (section === 'live') return <ProjectMonitor projectId={project.id} />;
  if (section === 'cicd') return <ProjectCIPipelines projectId={project.id} />;
  if (section === 'discovered_apps') return <ServicesView apps={plan.discovered_apps ?? []} />;

  const value: unknown = plan[section];
  const reason = unavailableReason(value);
  if (reason !== null) {
    return <Note tone="warning"><b>This section could not be generated.</b> Re-analyze the project to try again. {reason && <span className="mt-1 block text-gray-600">Reason: {reason}</span>}</Note>;
  }
  if (!value || (isObject(value) && !Object.keys(value).length)) {
    return <p className="py-8 text-center text-sm text-gray-500">Nothing was generated for this section. Re-analyze the project to try again.</p>;
  }
  switch (section) {
    case 'architecture': {
      const graph = plan.architecture;
      // Old projects stored the architecture as plain text.
      return typeof graph === 'object' && Array.isArray(graph.nodes) ? <ArchitectureDiagram graph={graph} /> : <Markdown text={asText(graph)} />;
    }
    case 'docker': return <DockerView value={value} />;
    case 'terraform': return <TerraformView value={value} />;
    case 'kubernetes': return <KubernetesView value={value} />;
    case 'monitoring': return <MonitoringView value={value} />;
    case 'security': return <SecurityView value={value} />;
    case 'cost_estimate': return <CostView value={value} />;
  }
}

/** Sections shown in a rearranged form, where the source text is still useful. */
const WITH_ORIGINAL: DetailSection[] = ['monitoring', 'security', 'cost_estimate'];

export default function ProjectDetails({ project, plan, section, onOpen }: {
  project: Project; plan: DeploymentPlan; section: DetailSection; onOpen: (section: DetailSection) => void;
}) {
  const info = SECTIONS.find((s) => s.key === section)!;
  const value: unknown = section === 'live' ? null : plan[section];
  const json = toObject(value);
  const original = WITH_ORIGINAL.includes(section) && value && unavailableReason(value) === null
    ? (json ? JSON.stringify(json, null, 2) : asText(value))
    : null;
  return (
    <div key={section} className={SECTION_TONE[section]}>
      <header className="mb-5 flex items-center gap-3.5 rounded-xl border border-(--tone-line) bg-(--tone-bg) px-4 py-3">
        <info.icon size={28} strokeWidth={1.8} className="shrink-0 text-(--tone)" />
        <div className="min-w-0">
          <h3 className="text-xl font-semibold tracking-tight text-(--tone)">{info.title}</h3>
          <p className="text-sm text-gray-600">{info.about}</p>
        </div>
      </header>
      <SectionBody project={project} plan={plan} section={section} onOpen={onOpen} />
      {original && (
        <div className="mt-8 border-t border-gray-100 pt-4">
          <Disclosure title="Original AI output">
            <div className="mb-2 flex justify-end"><CopyButton text={original} /></div>
            <div className="overflow-hidden rounded-lg border border-gray-200"><CodeBlock content={original} /></div>
          </Disclosure>
        </div>
      )}
    </div>
  );
}
