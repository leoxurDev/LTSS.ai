<div align="center">

# LTSS.ai — Multimodal AI Knowledge, SOP, TUD & Assessment Workspace

**Turn engineering walkthrough videos into full-timeline transcripts, Layman-to-Expert SOPs, synthesized Technical Understanding Books (TUDs), persistent AI Copilot Q&A, and 90%-pass certification assessments — stored compressed inside SQLite.**

[![Django 4.2](https://img.shields.io/badge/Django-4.2-092E20?style=flat-square&logo=django&logoColor=white)](https://www.djangoproject.com/)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Docker Ready](https://img.shields.io/badge/Docker-Ready-2496ED?style=flat-square&logo=docker&logoColor=white)](Dockerfile)
[![Kubernetes Manifests](https://img.shields.io/badge/Kubernetes-Kustomize-326CE5?style=flat-square&logo=kubernetes&logoColor=white)](k8s/kustomization.yaml)
[![CI Check](https://github.com/leoxurDev/LTSS.ai/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

[Quick Start](#-3-minute-local-quick-start-no-docker) • [User Guide (With Screenshots)](docs/USER_GUIDE.md) • [Deployment Guide (Local / Docker / K8s / Cloud)](docs/DEPLOYMENT_GUIDE.md) • [Architecture](docs/ARCHITECTURE.md) • [Changelog](CHANGELOG.md)

</div>

---

## Why LTSS.ai?

Engineering teams record hours of knowledge-transfer walkthroughs, onboarding calls, and technical tutorials that stay trapped in unsearchable videos. **LTSS.ai** solves this end-to-end:

- **Zero Hallucinations & Progressive Clarity:** Generates transcripts, SOPs, and TUD books strictly grounded in what was taught in the video—written in a **3-layer Layman-to-Expert format** (*In Plain English* intuition -> *Step-by-Step Code & Visuals* -> *Expert Internals & Labs*).
- **40%–87% DB Media Compression:** Automatically transcodes uploaded/linked videos (`FFmpeg H.264 + zlib`) and extracts deduplicated `WebP + zlib` keyframes directly into SQLite (`CompressedMedia`), streamed via **HTTP `206` Byte-Range** with zero loose media folder sprawl.
- **Apple-Inspired Frosted Glass UI:** Translucent Light & Dark vibrancy surfaces, iOS/macOS-style frosted segmented tabs, responsive scaling from **Smartwatch (`<360px`) to 4K**, floating generation status capsule, and a matching **Frosted Django Admin Console** (`/admin/`).
- **Self-Contained & Portable:** Every frontend asset (`Bootstrap 5`, `Alpine.js`, `HTMX`, `Lucide`, `Marked`, `Mermaid.js`) is self-hosted under `static/`—runs cleanly offline, on `localhost:8000`, in Docker, Kubernetes, or Cloud VMs.

---

## System Architecture

```mermaid
flowchart LR
    subgraph SG_In["1. Media Ingestion & Compression"]
        V["Video / YouTube / GDrive / SharePoint"] --> FF["FFmpeg H.264 + OpenCV WebP"]
        FF --> DB["SQLite CompressedMedia BLOBs"]
    end

    subgraph SG_AI["2. Grounded Multimodal AI (Gemini)"]
        DB -->|"Continuation Loop 00:00 -> End"| TR["Master Transcript"]
        TR --> SOP["Layman-to-Expert Technical SOP"]
        TR -->|"Topic Filter Modal"| TUD["Multi-Session TUD Book"]
        TUD --> QUIZ["Assessments (90% Pass + SME Key)"]
        TUD --> CHAT["Persistent Workspace AI Copilot"]
    end

    subgraph SG_Gov["3. Collaboration, Export & RBAC"]
        SOP --> DIFF["Revision Diff + SME Email Approval"]
        TUD --> EXP["DOCX & PDF Exports (Chrome PNG Charts)"]
        CHAT --> COPY["Copy Code / Copy Diagram / Copy Answer"]
    end
```

Deep architectural details & ER schema: **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

---

## Core Capabilities at a Glance

| Module | What It Does |
| :--- | :--- |
| **Workspaces & Sessions** | Organize recordings cleanly by system/project; ingest via **Local File Upload**, **Google Drive**, **SharePoint/OneDrive**, or **YouTube / Direct URL**. |
| **Full-Timeline Transcription** | Duration-aware Gemini File API transcription with automatic continuation passes so 15–60 minute videos never stop halfway; strips meme cutaways from screenshots. |
| **Grounded SOP & Enrich AI** | Builds actionable practical SOPs strictly from transcript content—paired with plain-English purpose, annotated code, verification steps, and `flowchart TD` / `graph TD` diagrams. |
| **Topic-Filtered TUD Books** | Scan session transcripts to exclude off-topic chatter, select only relevant engineering topics, and synthesize a comprehensive two-part reference book. |
| **In-Place Visual Rich Editor** | Edit Transcripts, SOPs, and TUDs directly inside the rendered document (`H1–H3`, Bold, Italic, Lists, `+ Flowchart`) or toggle **Raw Markdown** with full version diffing. |
| **Persistent Workspace Copilot** | Ask questions across all Workspace Transcripts, SOPs & TUD; page refreshes open a fresh **New Chat** while saving all prior threads under **Previous Chats** (`WorkspaceChatThread`). Includes one-click **Copy Answer**, **Copy Code**, and **Copy Diagram**. |
| **Certification Assessments** | Mixed **Single-Choice**, **Multi-Select**, **Matching**, and **Case Studies** graded automatically at a **`90%` pass threshold** with **SME-only Answer Keys** + PDF/DOCX export. |
| **Permanent Chart Exports** | Headless Chrome/Chromium renders Mermaid diagrams into permanent PNGs embedded cleanly alongside compressed DB screenshots inside `.docx` and `.pdf` exports. |
| **RBAC & Governance** | Zero hardcoded demo passwords (`/setup-superuser/` onboarding), 5 RBAC roles (`Administrator`, `Tech Lead`, `SRE`, `SME`, `Read-Only User`), tokenized SMTP SME sign-off (`/review/<token>/`), and mandatory Technical-Purpose Usage Advisory gate. |

---

## Visual Walkthrough Preview

| Technical Usage Gate & Workspaces Home | Workspace AI Copilot & Persistent Chats |
| :---: | :---: |
| ![Workspaces Home](docs/images/03-workspaces-home.png) | ![Workspace AI Copilot](docs/images/07-workspace-ai-copilot.png) |
| **Session Technical SOP & Live Rich Editor** | **Settings, Model Latency Benchmark & Frosted Admin** |
| ![Session SOP](docs/images/05-session-sop.png) | ![Settings Dark Mode](docs/images/09-settings-rbac.png) |

**See all 10 screenshots and step-by-step instructions in [docs/USER_GUIDE.md](docs/USER_GUIDE.md).**

---

## Role-Based Access Control (RBAC)

| Role | Access Summary |
| :--- | :--- |
| **Administrator / Superuser** | Full access: Workspaces, Sessions, AI Pipelines, Exports, Assessments + Answer Keys, Settings & User RBAC (`/settings/`), Django Admin (`/admin/`). |
| **Tech Lead** | Create/delete Workspaces & Sessions, run AI pipelines, edit/approve requests, manage & view Assessments (including SME Key). |
| **SRE** | Create Workspaces & Sessions, extract transcripts, generate/enrich SOPs, generate TUDs, take Assessments. |
| **SME** | View all docs, participate in tokenized review sign-offs (`/review/<token>/`), view & export SME Assessment Answer Keys. |
| **Read-Only User** | View Workspaces, Transcripts, SOPs & TUDs, download PDF/DOCX/MD, ask Workspace AI Copilot, take Assessments (`90%` pass). |

---

## 3-Minute Local Quick Start (No Docker)

### macOS / Linux
```bash
git clone https://github.com/leoxurDev/LTSS.ai.git
cd LTSS.ai
chmod +x run.sh
./run.sh
```

### Windows (PowerShell)
```powershell
git clone https://github.com/leoxurDev/LTSS.ai.git
cd LTSS.ai
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver 0.0.0.0:8000
```

Then open **`http://localhost:8000/`**:
1. Initialize your Superuser at `/setup-superuser/` (if not created via CLI) and click **`I Acknowledge & Proceed`**.
2. Go to **Settings & Roles** (`/settings/`), enter your [Google AI Studio Gemini API Key](https://aistudio.google.com/app/apikey), click **Test AI Reachability & Speed**, select the fastest reachable model, and click **Save All Settings**.

---

## Docker & Kubernetes Quick Start

### Docker Compose (Single Command)
```bash
cp .env.example .env
docker compose up -d --build
# Create superuser cleanly (or visit http://localhost:8000/setup-superuser/)
docker compose exec ltss-ai python manage.py createsuperuser
```

### Local Kubernetes (`Minikube` / `Kind` / `Docker Desktop`)
```bash
docker build -t ltss-ai:latest .
kubectl apply -k k8s/
kubectl -n ltss-ai port-forward svc/ltss-ai 8000:80
```
Open **`http://localhost:8000/`**!

For **AWS (EKS/EC2)**, **Google Cloud (GKE)**, **Azure (AKS)**, NGINX HTTPS configuration, backups, and troubleshooting, follow the complete **[Deployment Guide](docs/DEPLOYMENT_GUIDE.md)**.

---

## Repository Structure

```text
LTSS.ai/
├── ltss_project/               # Django settings, root URL routing, WSGI/ASGI entrypoints
├── core/                       # Primary Django application
│   ├── models.py               # Workspace, Session, CompressedMedia, Document, Assessment, WorkspaceChatThread
│   ├── views.py                # Auth, RBAC, streaming, AI orchestration, exports, assessments, chat APIs
│   ├── permissions.py          # Role permissions matrix (admin, lead, sre, sme, readonly)
│   ├── admin.py                # Superuser Django Admin registrations
│   ├── services/
│   │   ├── media_compression.py# FFmpeg H.264 + zlib video & WebP Q72 keyframe DB compression
│   │   ├── chart_renderer.py   # Cross-platform headless Chrome/Chromium Mermaid-to-PNG renderer
│   │   └── pipeline.py         # Background video ingestion & continuation pipeline
│   ├── templates/              # Apple-inspired Frosted Glass templates + Frosted Django Admin overrides
│   ├── migrations/             # Django schema migrations (0001..0004)
│   └── tests.py                # Automated RBAC, media compression, export & Copilot test suite
├── app/services/               # Gemini REST, Mermaid bracket-depth sanitizer, PDF/DOCX export, diff & SMTP
├── static/                     # Self-hosted Bootstrap 5, Alpine.js, HTMX, Lucide, Marked, Mermaid + Glass CSS
├── k8s/                        # Production Kubernetes manifests + Kustomize configuration
├── docs/                       # USER_GUIDE.md, DEPLOYMENT_GUIDE.md, ARCHITECTURE.md & 10 UI screenshots
├── .github/                    # GitHub Actions CI + Issue/PR templates
├── Dockerfile                  # Python 3.11 + FFmpeg + Chromium + Gunicorn container build
├── docker-compose.yml          # One-command container orchestration with persistent ./data SQLite volume
├── requirements.txt            # Python dependencies
├── run.sh                      # One-step macOS/Linux local launch script
├── CHANGELOG.md                # Release history (v1.0.0 -> v3.1.0)
├── CONTRIBUTING.md             # Developer setup & contribution checklist
└── SECURITY.md                 # Security architecture & production hardening policy
```

---

## Running Tests & CI Verification

```bash
./venv/bin/python manage.py check
./venv/bin/python manage.py test core --verbosity=2
```

GitHub Actions automatically runs Django system checks, database migrations, and the full `core` test suite on every push via [`.github/workflows/ci.yml`](.github/workflows/ci.yml).
