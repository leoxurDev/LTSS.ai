# LTSS.ai — Step-by-Step Illustrated User Guide

Welcome to **LTSS.ai** — an interactive, AI-powered technical knowledge, SOP, TUD Book, and skill-assessment platform built with Django and Google Gemini. Whether you are a complete beginner exploring an engineering codebase for the first time or a Tech Lead / SRE standardizing production runbooks, this step-by-step guide walks you through every screen from start to finish.

---

## Step 1: Sign In or Initialize Your First Superuser

1. Start LTSS.ai (see the [Deployment Guide](DEPLOYMENT_GUIDE.md) for Local, Docker, or Kubernetes startup steps) and open **`http://localhost:8000/`**.
2. On a fresh database with zero accounts, LTSS.ai routes you directly to **`/setup-superuser/`** so you can create your first **Administrator / Superuser** account safely (no insecure demo credentials exist).
3. Enter your **Username** and **Password** on the Sign In screen and click **Sign In**.

![Sign In Screen](images/01-login.png)

---

## Step 2: Review & Acknowledge Technical-Purpose Advisory

Every time you open a fresh session in LTSS.ai, a non-dismissible **Technical Purpose & Usage Advisory** dialog appears:

1. Confirm that you are using the workspace strictly for **technical architecture, code walkthroughs, operational SOPs, TUD books, and training** (no off-topic media or sensitive PII/secrets).
2. Click **`I Acknowledge & Proceed`** to unlock your workspace.

![Technical Purpose & Usage Advisory](images/02-tech-acknowledgement.png)

---

## Step 3: Explore Workspaces Home & Storage Telemetry

After acknowledging, you land on the **Workspaces Home** screen:

- **Top Navigation Bar:** Quick links to **Workspaces**, **Settings & Roles** (Admins), **Django Admin** (Superusers), Light/Dark **Appearance toggle**, and your active **Role badge**.
- **Telemetry Cards:** Live totals of active Workspaces, compressed Sessions, generated Documents (`TUD`/`SOP`), and total **DB Space Saved (%)**.
- **Search & Create:** Use **Filter workspaces...** to locate any workspace or click **`+ New Workspace`** (Admins / Tech Leads / SREs) to create one with Name, Domain, Description, and Default SME Email.

![Workspaces Home Dashboard](images/03-workspaces-home.png)

---

## Step 4: Upload Videos & Manage Sessions Inside a Workspace

Click **`Open Workspace ->`** on any card to open that Workspace:

1. Click **`Add Session`** and select any of the **4 supported ingestion methods**:
   - **Local Video / Audio Upload** (`.mp4`, `.mkv`, `.webm`, `.mp3`, `.wav`, `.m4a`)
   - **Google Drive Shared Link**
   - **SharePoint / OneDrive URL**
   - **YouTube / Direct Video URL**
2. When submitted, a floating frosted **Live Status Capsule** tracks progress while LTSS.ai compresses the video (`FFmpeg H.264 + zlib`) and extracts deduplicated `WebP + zlib` keyframes directly into SQLite—often saving **40%–87% storage space**.
3. Use the frosted **Segmented Switcher** (`Sessions`, `Technical Understanding Doc (TUD)`, `Assessments`) to navigate cleanly inside the workspace.

![Workspace Sessions Tab](images/04-workspace-sessions.png)

---

## Step 5: Open a Session -> Extract Full Transcript & Generate Technical SOP

Click **`Open Session ->`** on any session card to open the dedicated Session Workbench:

1. **Stream Video:** Watch your DB-compressed video directly with instant seek support (HTTP `206` Range streaming), or toggle **Split View** on desktop/4K screens to keep video and documentation side by side.
2. **Extract Transcript:** Click **`Extract Transcript`**. LTSS.ai monitors the complete video duration and automatically runs continuation passes for longer videos so topics from `00:00` through the very end are transcribed with verbatim on-screen code, timestamps, non-meme keyframe screenshots, **"In Plain English"** takeaways, and **"Expert Deep-Dive"** notes.
3. **Refine or Edit:** Use **Refine Transcript** for an AI editorial polish, or click **Edit Inline** to open the **in-place visual rich editor** (`H1/H2/H3`, Bold, Italic, Lists, `+ Flowchart`, or **Raw Markdown** mode).
4. **Generate Technical SOP:** Click **`Generate Technical SOP`** (or **Enrich SOP with AI** later) to build a grounded, Layman-to-Expert step-by-step practical runbook paired with Mermaid workflow diagrams, beginner mistake checks, and troubleshooting matrices.
5. **Download Anytime:** Export Transcripts or SOPs to **Word (`.docx`)**, **PDF (`.pdf`)**, or **Markdown (`.md`)**—complete with permanent PNG Mermaid diagrams and embedded keyframes.

![Session Technical SOP Workbench](images/05-session-sop.png)

---

## Step 6: Filter Relevant Topics & Synthesize a Technical Understanding Document (TUD Book)

Return to your Workspace and synthesize an end-to-end reference book across sessions:

1. Click **`Generate TUD (Relevant Topics)`**.
2. Check the transcribed sessions you want included.
3. Click **`Scan Transcripts for Relevant Topics`**. LTSS.ai inspects all transcripts and lists discovered technical topics while flagging unrelated chatter (`Off-topic`) unchecked by default.
4. Keep only relevant topics checked, add optional **Additional Focus Topics**, and click **`Generate Workspace TUD`**.
5. Switch to the **`Technical Understanding Doc (TUD)`** tab to read the synthesized two-part book featuring plain-English intuition, annotated examples, interactive Mermaid architecture flowcharts (`Copy Diagram` / `Fullscreen`), glossary cheatsheets, and hands-on practice tasks.

![Synthesized TUD Reference Book Preview](images/06-tud-book-preview.png)

---

## Step 7: Use Persistent "Ask Workspace AI" Copilot & Copy Controls

Click **`Ask Workspace AI`** in the Workspace header to launch an intelligent Q&A assistant grounded strictly in your Workspace's Transcripts, SOPs, and TUD:

- **Fresh Start on Refresh + Saved History:** Every page refresh opens on a crisp **New Chat** automatically, while all previous Q&A conversations are saved in SQLite and accessible via **`Previous Chats (N)`** so you can reopen or continue any old chat anytime.
- **One-Click Copy Everything:**
  - **`Copy Answer`** copies the full Markdown answer cleanly.
  - **`Copy Code`** appears in the header of every code snippet block.
  - **`Copy Diagram`** and **`Fullscreen`** appear in the header of every rendered Mermaid architecture diagram.

![Workspace AI Copilot with Persistent Chat and Copy Buttons](images/07-workspace-ai-copilot.png)

---

## Step 8: Send Documents for Tokenized SME Email Approval

1. On any **Technical SOP** or **Workspace TUD**, click **`Request SME Approval`**.
2. Enter the SME's email address and review notes. LTSS.ai dispatches an SMTP notification containing a unique, password-less tokenized link (`/review/<token>/`) plus a line-by-line revision diff summary.
3. The SME reviews the side-by-side diff and clicks **Approve & Sign Off** or **Request Changes**.

---

## Step 9: Create & Take Certification Assessments (`90%` Pass + SME Answer Key)

1. Open the **`Assessments`** tab inside your Workspace and click **`+ Generate Assessment`** (Admins / Tech Leads / SREs).
2. LTSS.ai builds balanced certification questions directly from your **Videos, SOPs, and TUD**, mixing:
   - Single-Choice (*Choose the Best Answer*)
   - Multi-Select (*Select All That Apply*)
   - Match the Following
   - Applied Engineering Case Studies
3. Learners click **`Take Assessment ->`** and must achieve **`90%` or higher** to pass (with unlimited retries).
4. **SMEs & Administrators** have an additional **`SME Answer Key`** button displaying verified answers, step-by-step explanations, source references, and `.docx`/`.pdf` key exports (strictly hidden from standard learner roles).

![Assessments Certification Tab](images/08-assessments-hub.png)

---

## Step 10: Configure Gemini Models, SMTP & RBAC in Settings

Administrators can click **`Settings & Roles`** (`/settings/`):

- **Google Gemini AI Engine:** Paste your API key, toggle Show/Hide, click **`Test AI Reachability & Speed`** to benchmark latency across live Gemini models (`ms ⚡`), click **`Pick Fastest`**, or click **`Refresh Available Models`** and save.
- **Email Approvals (SMTP) & Public URL:** Configure SMTP Host/Port/TLS/Credentials and verify delivery live with **`Test SMTP Connection`**.
- **Team & Role Access (Django RBAC):** Add new team accounts, adjust roles (`Administrator`, `Tech Lead`, `SRE`, `SME`, `Read-Only User`), or remove accounts cleanly.

![Settings & Role Access Console](images/09-settings-rbac.png)

---

## Step 11: Manage Raw Database Objects via Frosted Django Admin

Superusers can open **`Django Admin`** (`/admin/`), restyled to match LTSS.ai's Apple Frosted Glass Light & Dark theme, to inspect or manage `Workspaces`, `Sessions`, `CompressedMedia`, `Documents`, `Revisions`, `Assessments`, `WorkspaceChatThreads`, and `SystemSettings`.

![Frosted Glass Django Superuser Admin](images/10-django-admin.png)
