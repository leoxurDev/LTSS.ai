# LTSS - Multimodal AI Knowledge Management & SOP System

An enterprise-ready AI tool built with **FastAPI**, **Google Gemini 1.5/2.0 API**, and **SMTP Approval Workflows** designed to ingest video/audio recordings, extract timestamped transcripts with synchronized frame screenshots, generate comprehensive **System Understanding Documents (SUD)** and **Standard Operating Procedures (SOP)**, and manage **Subject Matter Expert (SME) change approvals**.

---

## 🌟 Key Features

### 1. Django Authentication & Superuser Admin
- Powered by Django Auth & Role Profiles (`Tech Lead`, `SRE`, `SME`, `Read-Only User`, `Administrator`).
- No default or demo credentials — initialize a Superuser via `./venv/bin/python manage.py createsuperuser` or `/setup-superuser/` on first launch, then manage users and compressed DB assets at `/admin/`.

### 2. Multi-tier Hierarchy: Applications & Sessions
- **Applications:** Group enterprise systems (e.g., Core Banking System, Payment Gateway, Claims Engine).
- **Sessions:** Organize multiple knowledge transfer sessions under each application with:
  - Session Name
  - Duration (auto-calculated from media or custom)
  - Designated SME Name & SME Approval Email
  - Status tracking (`Draft`, `Uploaded`, `Transcribed`, `Pending Approval`, `Approved`, `Changes Requested`)

### 3. Flexible Media Ingestion
- **Manual File Upload:** Video and audio files (`.mp4`, `.mkv`, `.webm`, `.mp3`, `.wav`, `.m4a`).
- **Google Drive Integration:** Ingest shared Google Drive video links automatically.
- **SharePoint / OneDrive Links:** Support for enterprise shared links.
- **External Video URLs:** Download and process recordings from YouTube, Vimeo, or direct MP4 streams.
- **Automatic Frame Extraction:** Powered by OpenCV (`cv2`) to capture key video snapshot frames at regular intervals.

### 4. Google Gemini Multimodal Pipeline
- **Multimodal Video & Audio Understanding:** Uploads recordings via Google Gemini File API to analyze visual UI actions, slides, code, diagrams, and spoken audio.
- **Multimodal Transcripts:** Synchronized timestamps (`[01:23]`), speaker identification, verbatim spoken dialogue, and visual summary badges paired with screenshot images.
- **System Understanding Document (SUD):**
  - Executive summary and mission-critical business context
  - High-level architecture with interactive **Mermaid.js** diagrams
  - Core functional modules and component tables
  - Data flows and transaction lifecycle **sequence diagrams**
  - Security, auth protocols (OAuth2/JWT/mTLS), and infrastructure
  - Operational gotchas, edge cases, and tribal knowledge
- **Standard Operating Procedure (SOP):**
  - Prerequisites and role access requirements
  - Sequential step-by-step procedure with commands and expected outputs
  - Verification probes and post-maintenance health checks
  - Rollback instructions and escalation matrix

### 5. Document Revision History & SME SMTP Approval Workflow
- **In-Browser Markdown Editor:** Edit SUDs and SOPs directly in the UI.
- **Automatic Diff Tracking:** Whenever an engineer edits a document, a unified line diff is computed and recorded with author notes and version incrementing.
- **Automated SMTP Email Dispatch:**
  - An email is automatically dispatched via SMTP to the designated Subject Matter Expert (SME).
  - Includes a secure, tokenized review link (`/review/{token}`) and a summary of changes.
- **Dedicated SME Sign-off Portal:**
  - Token-based access (no password barrier for busy SMEs).
  - Side-by-side unified diff view highlighting additions and deletions.
  - One-click **"Approve & Sign Off"** or **"Request Changes / Revisions"** with comments.
  - Automatically updates the application/session status and notifies the team.

### 6. Interactive Settings & Configuration
- **Google Gemini API Configuration:**
  - Save your Google AI Studio API key securely.
  - Model selection: `gemini-1.5-flash` (Recommended), `gemini-1.5-pro`, or `gemini-2.0-flash`.
  - Built-in **"Test Gemini Connection"** button with live status verification.
- **SMTP Server Configuration:**
  - Host, Port (587 / 465), Username, Password / App Password.
  - Sender email and sender display name.
  - STARTTLS toggle.
  - Built-in **"Send Test Email"** button to verify outbound email delivery.

---

## 🚀 Quick Start Guide

### 1. Launch the Application
Run the startup script from the root directory:
```bash
./run.sh
```

Or run manually with the virtual environment:
```bash
source venv/bin/activate
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver 0.0.0.0:8000
```

### 2. Access the Tool in Your Browser
- Open: [http://localhost:8000/](http://localhost:8000/)
- Django Superuser Admin: [http://localhost:8000/admin/](http://localhost:8000/admin/)
- Sign in with your superuser account (or create one on first launch at `/setup-superuser/`).

### 3. Configure Gemini API Key & SMTP Settings
1. Navigate to **"Gemini & SMTP Settings"** in the top navigation bar (or visit [http://localhost:8000/settings](http://localhost:8000/settings)).
2. Paste your Google Gemini API key from [Google AI Studio](https://aistudio.google.com/app/apikey).
3. (Optional) Enter your SMTP server details (e.g., `smtp.gmail.com` with a 16-character Google App Password) to enable email approval dispatches to SMEs.
4. Click **"Save All Configuration"**.

### 4. Create an Application & Ingest Sessions
1. Click **"New Application"** on the dashboard.
2. Enter the Application Name (e.g., *Claims Processing Portal*) and SME default email.
3. Open the application and click **"Add Session"**.
4. Choose your ingestion source:
   - File Upload (video/audio)
   - Google Drive share link
   - SharePoint link
   - Video URL (YouTube, Vimeo, etc.)
5. Click **"Create & Ingest Session"**.
6. Inside the session workspace, click **"Run Gemini Multimodal Extraction"** (or **"Populate Demo Data"** for instant sample verification).
7. Inspect the **Multimodal Transcript**, the rendered **SUD**, and the **SOP**.
8. Edit any document section, save with author notes, and watch the SME approval workflow dispatch via SMTP!

---

## 📁 Project Architecture

```
LTSS_tool/
├── app/
│   ├── config.py             # Settings manager (Gemini API key, SMTP credentials)
│   ├── database.py           # SQLite engine & session management
│   ├── models.py             # SQLAlchemy models (User, Application, Session, Documents, Revisions, Approvals)
│   ├── services/
│   │   ├── auth_service.py       # Password hashing, tokens & authentication
│   │   ├── diff_service.py       # Unified diff computation & HTML styling
│   │   ├── gemini_service.py     # Gemini Multimodal API calls & SUD/SOP prompts
│   │   ├── ingestion_service.py  # Video frame extraction (OpenCV) & URL downloads
│   │   └── smtp_service.py       # SMTP email dispatcher & SME notifications
│   └── templates/
│       ├── base.html             # Common layout, Tailwind CSS, Marked.js & Mermaid.js
│       ├── login.html            # User authentication screen
│       ├── dashboard.html        # Applications list & metrics
│       ├── application_detail.html # Sessions management & ingestion modal
│       ├── session_detail.html   # 4-tab workspace (Transcript, SUD, SOP, Revisions)
│       ├── settings.html         # Gemini & SMTP configuration with test buttons
│       └── sme_review.html       # Tokenized SME approval portal with diff viewer
├── static/
│   ├── uploads/              # Ingested recordings
│   └── frames/               # Extracted video frame screenshots
├── main.py                   # FastAPI server entry point and API routes
├── requirements.txt          # Python dependencies
├── run.sh                    # One-click execution script
└── ltss_tool.db              # SQLite persistent database
```
