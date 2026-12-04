# LTSS.ai — System Architecture & Technical Reference

This document provides an end-to-end architectural blueprint of **LTSS.ai**, designed for engineers, architects, SREs, and contributors.

---

## 1. High-Level System Topology

```mermaid
flowchart TD
    subgraph SG_Client["Browser Client (Smartwatch 180px to 4K)"]
        UI["Apple-Inspired Frosted Glass UI\n(Bootstrap 5 + Alpine.js + HTMX + Lucide)"]
        AckGate["Technical Purpose Gate\n(sessionStorage + Non-Dismissible Modal)"]
        MermaidJS["Client Mermaid Renderer\n(Self-Healing Sanitizer + Bomb Cleanup)"]
        CopyEngine["Clipboard Copy Engine\n(Copy Code / Diagram / Answer)"]
    end

    subgraph SG_Django["Django 4.2 Web & API Core (Gunicorn / WSGI)"]
        RBAC["RBAC & Session Auth\n(Admin, Tech Lead, SRE, SME, Read-Only)"]
        MediaStream["HTTP 206 Range Streamer\n(/media/db/id/)"]
        Pipeline["Async Background Pipeline\n(core/services/pipeline.py)"]
        Export["PDF & DOCX Exporter\n(fpdf2 + python-docx + Headless Chrome PNG)"]
        SMTP["SMTP Approval Dispatcher\n(Tokenized /review/token/)"]
    end

    subgraph SG_Storage["Compressed SQLite Storage (ltss_tool.db)"]
        DBCore["Workspaces, Sessions, Documents,\nRevisions, Approvals, Assessments"]
        DBMedia["CompressedMedia BLOBs\n(Video: H.264 + zlib | Frames: WebP + zlib)"]
        DBChat["WorkspaceChatThread &\nWorkspaceChatMessage"]
    end

    subgraph SG_AI["Google Gemini Multimodal REST Engine"]
        FileAPI["Gemini File Upload API\n(Direct Video & Audio Ingestion)"]
        GeminiLLM["Multimodal Transcription + Continuation,\nLayman-to-Expert SOP/TUD, Assessments, Q&A"]
    end

    UI --> AckGate
    AckGate --> RBAC
    RBAC --> Pipeline
    RBAC --> MediaStream
    RBAC --> Export
    RBAC --> SMTP
    Pipeline --> DBMedia
    Pipeline --> FileAPI
    FileAPI --> GeminiLLM
    GeminiLLM --> DBCore
    RBAC --> DBChat
    Export --> MermaidJS
    MediaStream --> DBMedia
```

---

## 2. Database Schema & Relationships (ER Diagram)

```mermaid
erDiagram
    User ||--|| UserProfile : "has role"
    User ||--o{ Workspace : "creates"
    User ||--o{ AssessmentAttempt : "submits"
    User ||--o{ WorkspaceChatThread : "owns"

    Workspace ||--o{ Session : "contains"
    Workspace ||--o{ Document : "stores"
    Workspace ||--o{ Assessment : "contains"
    Workspace ||--o{ WorkspaceChatThread : "hosts"

    Session ||--o{ CompressedMedia : "stores video/frames"
    Session ||--o{ TranscriptSegment : "has segments"
    Session ||--o{ Document : "generates Transcript/SOP"

    Document ||--o{ Revision : "tracks diffs"
    Document ||--o{ ApprovalRequest : "sends to SME"

    Assessment ||--o{ AssessmentAttempt : "grades >= 90%"
    WorkspaceChatThread ||--o{ WorkspaceChatMessage : "persists turns"
```

---

## 3. Media Compression & HTTP 206 Streaming Pipeline

To minimize disk footprint and make deployments self-contained across laptops, Docker containers, and Kubernetes PersistentVolumes:

```mermaid
sequenceDiagram
    participant User as User / Browser
    participant Django as Django Upload View
    participant FFmpeg as FFmpeg + OpenCV
    participant SQLite as CompressedMedia Table

    User->>Django: Upload Video / Provide URL (YouTube, GDrive, SharePoint)
    Django->>FFmpeg: Transcode H.264 MP4 (CRF 28, <= 720p) + zlib compress
    FFmpeg->>SQLite: Store single compressed video BinaryField + compression stats
    Django->>FFmpeg: Extract deduplicated WebP keyframes (Q72) + zlib
    FFmpeg->>SQLite: Store frame BinaryFields (typical 40-87% total DB savings)
    User->>Django: Seek / Play <video src="/media/db/<id>/">
    Django->>SQLite: Decompress cached stream -> serve HTTP 206 Partial Content
```

---

## 4. Full-Timeline Transcription, Grounded SOP & TUD Book Pipeline

1. **Duration Measurement & Continuation Loop (`core/services/pipeline.py` & `app/services/gemini_service.py`):**
   - Measures exact video length (`_probe_video_duration_seconds`).
   - Sends recording to Gemini File API (`responseMimeType: "application/json"`).
   - If the response stops before `72%` of total video duration (on recordings `>= 90s`), automatically issues up to 2 continuation passes against the already-uploaded `file_uri` from the last timestamp through the end.
   - Filters out comedic meme / B-roll cutaways from transcript screenshot embedding.
2. **Layman-to-Expert Strict Grounding:**
   - Prompts strictly forbid hallucinating backend servers, databases, Vault secrets, fake SLAs, or unrelated frameworks not present in the source media.
   - **Master Transcript:** Chronological chapters + verbatim on-screen code + `"In Plain English (Beginner Takeaway)"` + `"Expert Deep-Dive Note"`.
   - **SOP / Practical Guide:** Grounded prerequisites, step-by-step plain-English intuition + exact code/actions + expected visuals + beginner mistakes & recovery matrix.
   - **TUD Book (Part I + Part II):** Plaintext TOC (no broken `#anchor` links) + 3-layer mastery per topic (Beginner Intuition -> Annotated Step-by-Step Mechanics -> Expert Internals & Practice Labs).

---

## 5. Self-Healing Mermaid Sanitizer & Permanent Export Rendering

LLMs frequently emit Mermaid syntax with unquoted slashes, colons, HTML tags like `<style>` or `<p>`, or nested double quotes (`JS1["document.getElementById("main-title")"]`).

- **Server & Client Bracket-Depth Scanners (`app/services/mermaid_service.py` & `core/templates/core/base.html`):**
  - Scan flowchart/graph lines token-by-token outside brackets so nested parentheses inside `["..."]` never trigger round-node re-quoting.
  - Convert inner `"` to `'` and escape HTML tags (except `<br/>`) to `&lt;tag&gt;`.
  - Clean up any orphaned `#d<graphId>` Mermaid error SVG elements from `document.body` so stray syntax bombs never appear.
- **Permanent PDF & DOCX Charts (`core/services/chart_renderer.py` & `app/services/export_service.py`):**
  - Cross-platform headless Chrome/Chromium lookup (`CHROME_BIN` env -> macOS Chrome -> Linux `/usr/bin/chromium`) renders every Mermaid block into cropped high-DPI PNGs cached in `tmp_media/charts/`.
  - `export_service.py` embeds those PNGs plus `/media/db/<id>/` inline screenshots directly inside Word (`.docx`) and PDF (`.pdf`) exports with explicit `FontFace` indigo/zebra table resets.

---

## 6. Role-Based Access Control (RBAC) Matrix (`core/permissions.py`)

| Capability | Administrator / Superuser | Tech Lead | SRE | SME | Read-Only User |
| :--- | :---: | :---: | :---: | :---: | :---: |
| View Workspaces, Transcripts, SOPs & TUDs | Yes | Yes | Yes | Yes | Yes |
| Export PDF / DOCX / Markdown & Use AI Copilot | Yes | Yes | Yes | Yes | Yes |
| Take Assessments (`90%` pass threshold) | Yes | Yes | Yes | Yes | Yes |
| Create / Delete Workspaces & Upload Sessions | Yes | Yes | Yes | No | No |
| Run AI Transcription / Generate SOP / Enrich SOP | Yes | Yes | Yes | No | No |
| Generate TUD & Edit Documents Inline | Yes | Yes | Yes | No | No |
| Request SME Approval Emails & Manage Assessments | Yes | Yes | Yes | No | No |
| View & Export SME Assessment Answer Keys | Yes | Yes | No | Yes | No |
| Settings (`/settings/`) & User RBAC Management | Yes | No | No | No | No |
| Django Superuser Admin (`/admin/`) | Yes (Superuser/Staff) | No | No | No | No |
