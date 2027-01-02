// Copy and artwork for the landing page. Keep claims in step with PROJECT_GUIDE.md.
import coins from './art/coins.webp';
import container from './art/container.webp';
import gauge from './art/gauge.webp';
import island from './art/island.webp';
import lock from './art/lock.webp';
import pipes from './art/pipes.webp';
import wheel from './art/wheel.webp';

export interface Wish {
  wish: string;
  answer: string;
  /** Length of the string the tag hangs from, in px on a tall screen; shorter screens scale it down. */
  drop: number;
  /** Resting angle in degrees. */
  tilt: number;
}

export const WISHES: Wish[] = [
  { wish: 'I wish the Dockerfile was already there.', answer: 'The Docker agent writes it, and the Compose file too.', drop: 70, tilt: -2 },
  { wish: 'I wish I’d seen the bill first.', answer: 'You get a monthly estimate before anything is created.', drop: 128, tilt: 1.6 },
  { wish: 'I wish this error was in English.', answer: 'Failures come with a plain explanation and a suggested fix.', drop: 88, tilt: -1 },
  { wish: 'I wish we didn’t have to hand over our AWS keys.', answer: 'You create a role. We never see a key or a password.', drop: 140, tilt: 2.2 },
  { wish: 'I wish monitoring was set up before the outage.', answer: 'Prometheus and Grafana configs come with the rest.', drop: 76, tilt: -1.8 },
  { wish: 'I wish I could put it back how it was.', answer: 'Roll a deployment back from its results page.', drop: 118, tilt: 1.2 },
];

export interface Agent {
  name: string;
  art: string;
  backdrop: 'navy' | 'brown';
  description: string;
  files: string[];
}

export const AGENTS: Agent[] = [
  {
    name: 'Docker',
    art: container,
    backdrop: 'navy',
    description: 'Packs your app so it runs the same on every machine, based on the languages and ports found in your code.',
    files: ['Dockerfile', 'docker-compose.yml'],
  },
  {
    name: 'Terraform',
    art: island,
    backdrop: 'brown',
    description: 'Turns the architecture into code that builds your network, servers and database on AWS.',
    files: ['main.tf', 'variables.tf', 'terraform.tfvars'],
  },
  {
    name: 'Kubernetes',
    art: wheel,
    backdrop: 'navy',
    description: 'Writes manifests you can take to any cluster you already run.',
    files: ['deployment.yaml', 'service.yaml'],
  },
  {
    name: 'Pipelines',
    art: pipes,
    backdrop: 'brown',
    description: 'Sets up GitHub Actions so a push gets tested, built and shipped.',
    files: ['.github/workflows/deploy.yml'],
  },
  {
    name: 'Security',
    art: lock,
    backdrop: 'navy',
    description: 'Lists the risks it finds and writes the hardening to go with them.',
    files: ['RBAC', 'Network policies', 'Findings'],
  },
  {
    name: 'Monitoring',
    art: gauge,
    backdrop: 'brown',
    description: 'Prepares metrics and dashboards, so you hear about trouble before your users do.',
    files: ['prometheus.yml', 'Grafana dashboard'],
  },
  {
    name: 'Cost',
    art: coins,
    backdrop: 'navy',
    description: 'Estimates the monthly spend and points out where you could pay less.',
    files: ['Monthly estimate', 'Savings'],
  },
];

/** Sample figures only; the page labels them as such. */
export const SAMPLE_PLAN = [
  { resource: 'aws_vpc.main', note: 'A private network across two zones', monthly: 0 },
  { resource: 'aws_nat_gateway.main', note: 'Lets private services reach out', monthly: 33 },
  { resource: 'aws_lb.app', note: 'Load balancer with health checks', monthly: 17 },
  { resource: 'aws_ecs_service.app', note: '2 Fargate tasks, up to 10 under load', monthly: 36 },
  { resource: 'aws_db_instance.db', note: 'Multi-AZ database, 7-day backups', monthly: 52 },
];

/** `after`: ms from approval until this stage starts in the sample deployment. */
export const DEPLOY_STAGES = [
  { label: 'Plan ready for you', after: 0 },
  { label: 'Approved', after: 500 },
  { label: 'Creating the AWS resources', after: 1500 },
  { label: 'Deploying your app', after: 3100 },
  { label: 'Checking it’s healthy', after: 4600 },
  { label: 'Live', after: 5900 },
];

export interface Stop {
  name: string;
  description: string;
  /** Position along the infinity road, 0 to 1. */
  at: number;
  /** How far the label is pulled from the road towards the middle of its loop, 0 to 1. */
  inset: number;
}

export const STOPS: Stop[] = [
  { name: 'Upload', description: 'Paste a GitHub URL or drop in a ZIP. Pick basic or scalable.', at: 0.045, inset: 0.46 },
  { name: 'Analyse', description: 'The code is scanned for languages, ports and databases. Then the agents get to work, and you can watch the log.', at: 0.2, inset: 0.5 },
  { name: 'Connect', description: 'Create a role in your AWS account with one CloudFormation template. Infra Genie scans what’s already there.', at: 0.36, inset: 0.3 },
  { name: 'Review', description: 'Read the Terraform plan: every resource it wants to create, and roughly what each month will cost.', at: 0.56, inset: 0.46 },
  { name: 'Approve', description: 'Tick the box and sign off. Terraform builds the infrastructure and your app is deployed onto it.', at: 0.71, inset: 0.66 },
  { name: 'Live', description: 'Health checks confirm it’s up. Push again and the pipeline takes the next lap.', at: 0.87, inset: 0.5 },
];

export const KEY_FACTS = [
  { title: 'No passwords, no access keys.', body: 'You run a CloudFormation template that creates one role in your AWS account. We never ask for an AWS login.' },
  { title: 'A lock only you can match.', body: 'The role trusts Infra Genie alone, and only with an External ID that is unique to you.' },
  { title: 'Access that expires.', body: 'Each job borrows the role for 15 minutes at a time. Delete the role and we’re locked out.' },
];

export const PROFILES = {
  basic: {
    name: 'Basic',
    summary: 'As few AWS services as possible, for the lowest bill.',
    specs: [
      ['Network', 'Your account’s default VPC'],
      ['App', '1 Fargate task'],
      ['Database', 'One zone, db.t4g.micro'],
      ['Redis', '1 node'],
    ],
  },
  scalable: {
    name: 'Scalable',
    summary: 'High availability and autoscaling from the first deploy.',
    specs: [
      ['Network', 'Its own VPC across two zones'],
      ['App', '2 to 10 tasks, scaled on CPU and memory'],
      ['Database', 'Multi-AZ db.t4g.small, encrypted, 7-day backups'],
      ['Redis', 'Primary and replica with automatic failover'],
    ],
  },
};

export const HOMES = [
  { app: 'A static site', target: 'S3 and CloudFront' },
  { app: 'A containerised app or API', target: 'ECS Fargate' },
  { app: 'An app that needs a server', target: 'EC2, set up by Ansible' },
  { app: 'A SQL database', target: 'RDS' },
  { app: 'MongoDB', target: 'DocumentDB' },
  { app: 'Kubernetes and serverless', target: 'EKS and Lambda, planned', planned: true },
];

export const QUESTIONS = [
  { q: 'What do I need to start?', a: 'A GitHub repository URL or a ZIP of your code. You can read the analysis and every generated file before you connect an AWS account.' },
  { q: 'Can it change my AWS account without asking?', a: 'No. It can scan what’s already there and prepare a plan. Creating or changing resources needs your approval, and a changed plan needs a new one.' },
  { q: 'What if a deployment fails?', a: 'You see which step failed, a plain explanation of the AWS or Terraform error, and a suggested fix. You can also roll a deployment back.' },
  { q: 'Does it only work with AWS?', a: 'For deploying, yes. Azure and Google Cloud are on the roadmap.' },
  { q: 'Does it deploy to Kubernetes?', a: 'It writes the Kubernetes manifests today, and you can use them on your own cluster. Deploying to EKS from Infra Genie is planned.' },
  { q: 'Are the cost figures exact?', a: 'They’re estimates based on the resources in your plan. Your AWS bill depends on real usage.' },
];
