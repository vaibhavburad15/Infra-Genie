# InfraGenie — Explained Simply

This guide explains what InfraGenie is and how it works, in plain language. It's meant for anyone new to the project, including people who don't know much about cloud or DevOps yet.

For setup commands and the full feature list, see [README.md](README.md).

---

## 1. What is InfraGenie? (The one-line answer)

**InfraGenie takes your app's code and helps you put it on the internet (on AWS), using AI to do most of the boring setup work.**

Normally, getting an app running on a cloud like AWS means writing many setup files by hand: Dockerfiles, Terraform files, CI/CD pipelines, server configs, and so on. That takes time and expertise. InfraGenie reads your code, figures out what it needs, writes those files for you, and can then actually create the servers and deploy the app. It always asks for your approval before changing anything in the cloud.

### A real-life comparison

Think of it like hiring a building contractor:

| Building a house                                   | InfraGenie                                             |
| -------------------------------------------------- | ------------------------------------------------------ |
| You show the contractor what you want to build     | You upload your code (ZIP file or GitHub link)         |
| The contractor studies it                          | InfraGenie analyzes your code                          |
| Specialists (plumber, electrician…) draw up plans  | AI "agents" each write one kind of setup file          |
| You review the blueprint and the cost estimate     | You review a **Terraform plan** (what will be created) |
| You sign off, then construction starts             | You click **Approve & deploy**, then AWS resources get created |
| The house is ready and inspected                   | Your app is deployed and health-checked                |

---

## 2. Basic terms you'll see

You don't need to be an expert, but these words come up a lot:

| Term | What it means in simple words |
| ---- | ----------------------------- |
| **Cloud / AWS** | Renting computers and services from Amazon over the internet, instead of owning servers. |
| **Infrastructure** | All the "stuff" your app needs to run: servers, databases, networks, storage. |
| **Docker / container** | A way to pack your app and everything it needs into one box, so it runs the same everywhere. |
| **Terraform** | A tool where you *write down* the infrastructure you want in a file, and it creates it for you. This is called "Infrastructure as Code". |
| **Terraform plan** | A preview: "here's exactly what I'm about to create/change/delete". Nothing happens yet. |
| **Terraform apply** | Actually doing it: creating the resources in AWS. |
| **Ansible** | A tool that logs into a server and sets it up (installs software, copies your app, starts it). |
| **Kubernetes** | A system for running many containers at scale. |
| **CI/CD** | Automation that tests and deploys your code every time you push changes (e.g. GitHub Actions). |
| **LLM** | A Large Language Model, the AI "brain" that reads code and writes text and files. |
| **AI agent** | One AI worker with one job (e.g. "write the Dockerfile"). |
| **EC2 / ECS / S3 / RDS** | AWS services: EC2 = virtual server, ECS Fargate = run containers without managing servers, S3 + CloudFront = host static websites, RDS = managed database. |

---

## 3. The big picture: what the user does

Here's the journey from a user's point of view:

1. **Sign up / log in.** Registration uses a one-time code (OTP) sent by email.
2. **Create a project.** Upload a `.zip` of your code, or paste a GitHub repository URL, and pick the kind of infrastructure you want:
   - **Basic deployment**: as few AWS services as possible, lowest cost.
   - **Scalable infrastructure**: production-grade, with high availability and autoscaling.

   Every AI agent is told which one you picked, so all the generated files match it.
3. **Wait for analysis.** InfraGenie scans the code and runs its AI agents. You can watch live logs.
4. **Look at the results.** You get generated Dockerfiles, Terraform, Kubernetes files, CI/CD pipelines, monitoring configs, security advice, architecture suggestions, and cost estimates.
5. **Connect your AWS account.** InfraGenie gives you a CloudFormation template. You run it in your AWS account, and it creates a special role that lets InfraGenie work in your account safely. You never hand over your AWS password or keys.
6. **Scan your AWS account (discovery).** InfraGenie looks at what already exists in your AWS account.
7. **Create a deployment.** InfraGenie writes the Terraform files and runs `terraform plan`, so you see exactly what will be created and roughly what it costs.
8. **Approve.** You tick an acknowledgement box and click **Approve & deploy**. If anything changed since you reviewed it, you're shown the new plan to approve again.
9. **Deploy.** Terraform creates the resources, then your app is deployed to them (for example, set up on a server with Ansible, or pushed as a container image).
10. **Verify.** InfraGenie runs health checks to confirm the app is really up. If something fails, it explains the error in plain words and suggests a fix.

---

## 4. How it's built (the parts of the system)

InfraGenie has a few main pieces that talk to each other:

```text
   You (browser)
        │
        ▼
 ┌──────────────┐        ┌──────────────┐
 │   Frontend   │ ─────► │   Backend    │ ◄──► PostgreSQL (saves users, projects, deployments)
 │ React website│        │ FastAPI (API)│
 └──────────────┘        └──────┬───────┘
                                │ puts long jobs in a queue
                                ▼
                         ┌──────────────┐
                         │    Redis     │  (the to-do list / queue)
                         └──────┬───────┘
                                ▼
                         ┌──────────────┐
                         │    Worker    │  does the slow work:
                         │  (RQ jobs)   │  AI analysis, Terraform, Ansible
                         └──────┬───────┘
                    ┌───────────┼────────────┐
                    ▼           ▼            ▼
                 AI model   Terraform     Your AWS
                 (LLM)      / Ansible     account
```

**Why the worker and queue?** Analyzing code with AI and creating cloud resources can take many minutes. If the website waited for that, it would freeze. So the backend hands the job to a **worker** via a **queue** (Redis), replies to you immediately, and the worker does the heavy lifting in the background. Progress is streamed back to your screen as live logs.

### Each piece in one sentence

| Piece | Technology | Job |
| ----- | ---------- | --- |
| **Frontend** | React + TypeScript + Vite + Tailwind | The website you click around in. |
| **Backend API** | Python + FastAPI | Receives requests, checks login, saves data, queues jobs. |
| **Database** | PostgreSQL | Remembers users, organizations, projects, deployments, cloud accounts, audit logs. |
| **Queue** | Redis + RQ | Holds background jobs waiting to be done. |
| **Worker** | Python (`worker.py`) | Picks up jobs and runs them. |
| **AI model** | Any OpenAI-compatible LLM served by vLLM (set with `LLM_BASE_URL` and `LLM_MODEL`) | Reads code and writes infrastructure files. |
| **AI orchestration** | LangGraph | Decides which AI agent runs when. |
| **Cloud tools** | Terraform, Ansible, boto3 (AWS SDK) | Actually create and configure things in AWS. |

---

## 5. How the analysis works (the AI part)

When you create a project, the worker runs this step by step:

**Step 1: Get the code.** It unzips your upload, or clones your GitHub repo.

**Step 2: Static analysis (no AI).** A normal program ([backend/analysis/static_analysis.py](backend/analysis/static_analysis.py)) scans the files to find facts: which languages, frameworks, versions, ports, and databases you use. Because it doesn't need the AI, these results appear even if the AI server is down. The AI is given these real facts so it builds on them instead of guessing.

**Step 3: The AI pipeline** ([backend/analysis/agents.py](backend/analysis/agents.py)). LangGraph runs the agents in this order:

```text
Analyze project ──► Discover apps ──► Pick deployment strategy ──► Run specialist agents ──► Combine results
```

The specialist agents are like a team of experts working at the same time:

| Agent | What it produces |
| ----- | ---------------- |
| 🐳 Docker Agent | Dockerfiles and Docker Compose files |
| ☸️ Kubernetes Agent | Kubernetes manifests |
| 🔄 CI/CD Agent | GitHub Actions pipelines |
| 🏗️ Architecture Agent | Suggested architecture (what components you need and how they connect) |
| 📊 Monitoring Agent | Prometheus + Grafana configs |
| 🔐 Security Agent | Security risks and hardening advice |
| 💰 Cost Agent | Cost estimates and ways to save money |
| ☁️ Terraform Agent | Terraform files (runs **after** the Architecture Agent, because it uses that design) |

The first seven run **in parallel** to save time. If some agents fail, the rest still finish and you get partial results instead of nothing.

---

## 6. How deployment works (the cloud part)

### Choosing *where* to deploy

[backend/deployment/strategy.py](backend/deployment/strategy.py) looks at your app and picks the right AWS service:

| Your app looks like…              | InfraGenie picks                   | Status   |
| --------------------------------- | ---------------------------------- | -------- |
| A static website (just HTML/JS)   | S3 + CloudFront                    | ✅ Works |
| A containerized app or API        | ECS Fargate (+ ECR to store images) | ✅ Works |
| An app that needs a normal server | EC2 (set up with Ansible)          | ✅ Works |
| Uses a SQL database               | RDS                                | ✅ Works |
| Uses MongoDB                      | DocumentDB                         | ✅ Works |
| Kubernetes                        | EKS                                | 🚧 Planned |
| Serverless functions              | Lambda                             | 🚧 Planned |

### Basic vs scalable infrastructure

| | Basic | Scalable |
| --- | --- | --- |
| Network | Account's default VPC | Its own VPC across 2 availability zones, with public and private subnets and a NAT gateway |
| Containers (ECS Fargate) | 1 task | 2–10 tasks, scaled automatically on CPU and memory |
| Database (RDS) | Single-AZ `db.t4g.micro` | Multi-AZ `db.t4g.small`, 7-day backups, encrypted storage that grows automatically |
| Redis / MongoDB | 1 node | Primary + replica with automatic failover / 2 DocumentDB instances |
| Extras | — | CloudFront HTTPS in front of the API, Container Insights, CloudWatch alarms, ECR image scanning |

Apps deployed to EC2 (no Dockerfile) stay on one server in both profiles. Add a Dockerfile to get the autoscaling container setup.

### Terraform is written once

The Terraform agent writes the Terraform during **project analysis**. Instead of real names and a region, the files use two variables: `name_prefix` and `aws_region`. When you create a deployment, InfraGenie **reuses those files** and fills in the two values in `terraform.tfvars`. It writes new Terraform only if something it depends on has changed, such as the profile, the detected services, the hosting mode, or production backups on the basic profile. It also writes new Terraform if the account has no default VPC, or if a plan using the reused files failed.

Common app shapes use ready-made templates ([backend/deployment/terraform_templates.py](backend/deployment/terraform_templates.py)), which are instant. Other shapes are written by the AI, and each attempt is validated before it is used.

### The safety steps

Creating cloud resources costs real money and can break things, so InfraGenie is careful:

1. **Generate and check Terraform.** The AI-written Terraform is cleaned up and validated ([backend/deployment/planner.py](backend/deployment/planner.py)). For example, it checks for broken syntax or stray non-Terraform text, and confirms the security rules open the ports the app needs.
2. **Plan only.** It runs `terraform init`, `validate`, and `plan`. Nothing is created yet.
3. **Human approval.** You must review and approve.
4. **Re-check before applying.** Right before applying, it makes a fresh plan and compares it to the one you approved. If they differ, you approve again.
5. **Apply, deploy, verify.** Terraform creates resources, the app is deployed ([backend/deployment/adapter.py](backend/deployment/adapter.py)), and health checks confirm it's working.
6. **Friendly errors.** If something fails, [backend/deployment/errors.py](backend/deployment/errors.py) turns cryptic AWS/Terraform errors into a plain explanation plus a suggested fix.

### Deployment stages

A deployment moves through these stages, which you'll see in the UI:

```text
planning → plan_ready → awaiting_approval → approved → applying
        → infrastructure_ready → deploying_application → verifying → deployed ✅
```

If a step fails, the status says *which* step failed (for example `plan_failed`, `apply_failed`, `verification_failed`), so you know where to look.

### Connecting AWS safely

InfraGenie **never asks for your AWS password or access keys**. Instead ([backend/aws/connection.py](backend/aws/connection.py)):

- You run a CloudFormation template in your AWS account. It creates a role called `InfraGenieExecutionRole`.
- That role trusts only InfraGenie's AWS account, and only with a secret "External ID" unique to you.
- When InfraGenie needs to work, it temporarily "assumes" that role (using AWS STS) and gets short-lived credentials.

More detail: [docs/aws-connection.md](docs/aws-connection.md) and [docs/aws-connection-flow.md](docs/aws-connection-flow.md).

---

## 7. Where things live in the code

### Backend (`backend/`)

`main.py` (the API app, started with `uvicorn main:app`) and `worker.py` (the background
worker) stay at the top. Everything else is grouped by area:

| Folder | File | What it does |
| ------ | ---- | ------------ |
| | [main.py](backend/main.py) | The main API: login, organizations, projects, deployments, Ansible endpoints. Includes the routers in `api/`. |
| | [worker.py](backend/worker.py) | Starts the background worker (and makes sure Redis is running). |
| | [monitor.py](backend/monitor.py) | Starts live monitoring: checks every deployed project every 30 seconds. |
| `monitoring/` | | The checks, outage rules, and the charts and logs read from CloudWatch. API: [api/monitoring.py](backend/api/monitoring.py). |
| `core/` | [config.py](backend/core/config.py) | Reads settings from the `.env` file. |
| | [models.py](backend/core/models.py) | Database tables (User, Project, Deployment, CloudAccount…) and request/response shapes. |
| | [llm.py](backend/core/llm.py) | Talks to the AI model (with timeouts and a limit on parallel calls). |
| | [secret_box.py](backend/core/secret_box.py) | Encrypts secrets stored in the database (GitHub tokens). |
| `api/` | [cloud.py](backend/api/cloud.py) | Connecting AWS accounts safely. |
| | [discovery.py](backend/api/discovery.py) | Scanning what already exists in an AWS account. |
| | [readiness.py](backend/api/readiness.py) | Production readiness checks and the AWS requests Infra Genie files. |
| | [cicd.py](backend/api/cicd.py) | Continuous deployment: GitHub connection, pipelines, workflow runs. |
| | [agents.py](backend/api/agents.py) | Turning individual AI agents on or off. |
| `aws/` | [connection.py](backend/aws/connection.py) | Assumes the customer's IAM role (STS). |
| | [discovery.py](backend/aws/discovery.py) | Lists existing AWS resources. |
| | [readiness.py](backend/aws/readiness.py) | Quotas, account restrictions, and filing/tracking fixes with AWS. |
| | [terraform_demand.py](backend/aws/terraform_demand.py) | Works out what a deployment's Terraform needs from the account. |
| `deployment/` | [strategy.py](backend/deployment/strategy.py) | Decides which AWS service to use. |
| | [planner.py](backend/deployment/planner.py) | Builds, validates, plans, and applies Terraform. |
| | [terraform_templates.py](backend/deployment/terraform_templates.py) | Ready-made Terraform building blocks. |
| | [infra_profiles.py](backend/deployment/infra_profiles.py) | The basic / scalable infrastructure profiles. |
| | [adapter.py](backend/deployment/adapter.py) | Deploys the app after infrastructure exists, then health-checks it. |
| | [ansible_engine.py](backend/deployment/ansible_engine.py), `ansible/` | Sets up EC2 servers using Ansible (runs inside a Docker container). |
| | [errors.py](backend/deployment/errors.py) | Turns errors into plain-English messages with suggested fixes. |
| `analysis/` | [agents.py](backend/analysis/agents.py) | The AI agents and the LangGraph pipeline. |
| | [static_analysis.py](backend/analysis/static_analysis.py) | Non-AI code scanner that detects languages, frameworks, and so on. |
| | [zip_validation.py](backend/analysis/zip_validation.py) | Checks uploaded ZIP files are safe and valid. |
| `cicd/` | [pipeline.py](backend/cicd/pipeline.py) | Renders the GitHub Actions workflow and the GitHub OIDC role Terraform. |
| | [service.py](backend/cicd/service.py) | Generates pipelines, creates the role, opens the pull request, reads runs. |
| | [github_client.py](backend/cicd/github_client.py) | Small GitHub REST client. |
| `jobs/` | [tasks.py](backend/jobs/tasks.py) | Background jobs: analyze a project, plan a deployment, run a deployment, run Ansible. |

### Frontend (`frontend/src/`)

| Folder / file | What it does |
| ------------- | ------------ |
| [App.tsx](frontend/src/App.tsx) | Decides which page to show (landing, login, or the main app). |
| [api.ts](frontend/src/api.ts) | All calls from the website to the backend. |
| [pages/](frontend/src/pages/) | One file per screen: Projects, Cloud Accounts, Deployments, Ansible, Security, Cost, Reports, and more. |
| [components/](frontend/src/components/) | Reusable pieces: sidebar, header, AWS connect wizard, architecture diagram, error panel. |
| [landing/](frontend/src/landing/) | The public marketing homepage. |
| [context/](frontend/src/context/) | Keeps track of the logged-in user. |

---

## 8. Running it on your computer (short version)

You need **Docker Desktop**, **Python 3.10+**, **Node.js 18+**, and access to an AI model server (vLLM).

1. Copy `.env.example` to `.env` and fill in the values. The important ones are `DATABASE_URL`, `REDIS_URL`, `LLM_BASE_URL`, `LLM_MODEL`, and `SECRET_KEY`.
2. Start everything with Docker:

   ```bash
   docker-compose up -d postgres redis
   docker-compose build backend worker
   docker-compose up backend worker frontend
   ```

3. Open **http://localhost:5173** in your browser (the API runs on http://localhost:8000).

Tips:

- **No email server?** Leave `SMTP_HOST` empty and the sign-up code (OTP) is printed in the backend console instead.
- **"Context window is too small"?** The model server accepts too few tokens per request. Large projects are split to fit automatically, but start vLLM with `--max-model-len 32768` or more for best results (Terraform for unusual projects needs it).
- **AI timing out?** Raise `LLM_TIMEOUT` or lower `LLM_MAX_CONCURRENCY` in `.env` (slow GPUs struggle when many agents run at once).
- **Deploying to real AWS** requires the AWS settings at the bottom of `.env.example`, plus a connected AWS account.

For the non-Docker setup, see [README.md](README.md).

---

## 9. Summary

- **Input:** your app's code.
- **What happens:** a code scanner + a team of AI agents figure out what your app needs and write all the setup files.
- **Output:** ready-to-use Docker, Terraform, Kubernetes, CI/CD, monitoring, security, and cost reports.
- **Bonus:** with your approval, it creates real AWS infrastructure, deploys your app, and checks that it works.
- **Safety:** nothing touches your cloud without an explicit approval, and AWS access uses temporary, limited credentials instead of your keys.
