# Release Changelog — LTSS.ai

All notable architectural upgrades, UI redesigns, AI pipeline improvements, and bug fixes are recorded here.

---

## [v3.1.0] — Apple Frosted Glass Redesign, Persistent Chat, Self-Healing Mermaid & Cloud Deployment
### Added
- **Mandatory Technical-Purpose Advisory Gate (`#techPurposeAckModal`):** Non-dismissible confirmation dialog upon opening the app (`I Acknowledge & Proceed`), reinforcing strictly technical usage and resetting cleanly across sign-outs and fresh browser sessions.
- **Persistent Workspace AI Copilot (`WorkspaceChatThread` & `WorkspaceChatMessage`, migration `0004`):**
  - Page reloads open cleanly on a **New Chat** while persisting all past Workspace Q&A conversations in SQLite.
  - Added **Previous Chats** switcher (reopen prior multi-turn conversations or delete old threads) and registered chat models in Django Admin.
- **Universal Copy Controls:** One-click **`Copy Code`** headers on all fenced code blocks, **`Copy Diagram`** buttons on rendered Mermaid charts, and **`Copy Answer`** on every Workspace AI reply.
- **Frosted Live Status Capsule (`#ltssStatusHud`):** Floating dynamic glass capsule with rotating ring, live `MM:SS` elapsed timer, cycling stage captions, and modal auto-dismissal during TUD, SOP, Transcript Refinement, Assessment Generation, and Media Upload.
- **Frosted Glass Django Admin (`/admin/`):** Custom `admin/base_site.html` + `ltss-admin-glass.css` matching LTSS.ai's Light & Dark vibrancy theme, synced theme switcher, and `← Back to App` pill.
- **Complete Container & Kubernetes Stack:** Added production `Dockerfile` (Python 3.11 + FFmpeg + Chromium + Gunicorn), `docker-compose.yml`, `.dockerignore`, `.env.example`, cross-platform `CHROME_BIN` resolution, configurable `LTSS_DB_PATH`, GitHub Actions CI (`.github/workflows/ci.yml`), and full `k8s/` Kustomize manifests.
- **Complete Documentation Suite:** Rewrote `README.md`, `docs/USER_GUIDE.md` (with 10 live app screenshots), `docs/DEPLOYMENT_GUIDE.md`, `docs/ARCHITECTURE.md`, `CONTRIBUTING.md`, `SECURITY.md`, and `CHANGELOG.md`.

### Changed & Fixed
- **UI & Navbar Cleanup:** Removed top-center `Theater` and small icon clutter; upgraded to Apple-inspired frosted vibrancy panels (`backdrop-filter: blur(26px–28px) saturate(185–190%)`), tinted icon squircles, and iOS/macOS frosted segmented controls (`Sessions`, `TUD`, `Assessments`, `Transcript`, `Technical SOP`, `DB Frames`, `Revisions`) without macOS traffic-light window dots.
- **Workspace Topic Scan Fix:** Fixed `"No distinct topics found"` caused by `"transcript"` vs `"transcript_content"` key mismatch between `_collect_sessions_payload` and `extract_relevant_topics_from_sessions`, preferring complete Master Transcripts over partial raw segments and escaping HTML tags in topic labels.
- **Mermaid Syntax Bomb Elimination:** Replaced overlapping regexes in `sanitize_mermaid_code` and `sanitizeMermaidClient` with a bracket-depth-aware scanner that preserves nested parentheses/quotes and escapes `<style>`/`<p>` tags, plus `_purgeStrayMermaidBombs` DOM cleanup so `Syntax error in text (mermaid 10.9.3)` SVGs never leak onto pages.
- **Settings Dark-Mode Contrast & SMTP Test Fix:** Fixed Bootstrap white `.table` override washing out dark-mode RBAC rows (`glass-table`), styled `<select.glass-input>` options for dark mode, added secret visibility toggles + `Configured`/`Saved` badges, exposed `TLS Encryption`, and wired **Test SMTP Connection**.

---

## [v3.0.0] — Grounded Layman-to-Expert AI Pipeline, Assessments & PDF/DOCX Export Fixes
### Added
- **Certification Assessments Engine (`Assessment` & `AssessmentAttempt`, migration `0003`):** Generates grounded Single-Choice, Multi-Select, Matching, and Case Study assessments across Videos, SOPs, and TUDs with a strict **90% pass threshold**, automatic grading, SME-only Answer Key view (`/assessments/<id>/answer-key/`), and DOCX/PDF Answer Key export.
- **Dual-Mode Visual Rich Editor:** In-place `contenteditable` visual editor + sticky toolbar (`H1`/`H2`/`H3`, Bold, Italic, Lists, `+ Flowchart`) with Raw Markdown toggle on Transcript, SOP, and TUD tabs.
- **Full-Timeline Transcription Continuation:** Added duration probing (`_probe_video_duration_seconds`) and up to 2 automatic Gemini continuation passes when long video transcriptions stop below `72%` of total video duration.

### Fixed
- **Eliminated Synthetic Enterprise Hallucinations:** Replaced rigid SRE/DevOps prompt boilerplate across SOPs, Enriched SOPs, Transcript Refinement, and TUD Book synthesis with strict source grounding + 3-layer **Layman-to-Expert** progression (*In Plain English* -> *Step-by-Step Code & Visuals* -> *Expert Mechanics & Labs*).
- **PDF Table & Inline Image Export Fixes (`export_service.py`):** Reset code-block dark slate fill `(15, 23, 42)` before tables (`FontFace` indigo headers + alternating row fill), extracted inline `![...](...)` screenshots inside bullets/callouts, wrapped long code lines cleanly, stripped broken `#anchor` links, and added contextual Mermaid captions.
- **Inline Toolbar Visibility (`x-show` vs `.d-flex` / `.d-grid`):** Wrapped Alpine `x-show` containers outside Bootstrap display utilities and added `[x-cloak]` CSS.

---

## [v2.0.0] — Django 4.2 Architecture, Compressed DB Media & Multi-Display Glass UI
### Added
- Migrated web platform from FastAPI/SQLAlchemy (`app/`) to **Django 4.2** (`ltss_project/`, `core/`, `core/permissions.py`) while reusing core AI/Export/SMTP services.
- **SQLite Compressed Media Engine (`CompressedMedia`, `core/services/media_compression.py`):** Compresses videos (`FFmpeg H.264 + zlib`) and extracted keyframes (`WebP Q72 + zlib`) directly inside SQLite with HTTP `206` Byte-Range video streaming (`/media/db/<id>/`).
- **First-Run Superuser Onboarding (`/setup-superuser/`):** Removed all hardcoded/demo credentials cleanly.
- **Relevant-Topic TUD Filtering (`extract_relevant_topics_from_sessions`):** Workspace modal to scan transcripts, exclude off-topic chatter, and synthesize multi-session TUD books.
- **Workspace AI Copilot (`workspace_copilot_qa`) & Live Gemini Latency Benchmarker:** Benchmark live models in `/settings/` and pick the fastest model.

---

## [v1.0.0] — Initial LTSS Multimodal Prototype
- Initial FastAPI prototype supporting manual/URL video ingestion, Gemini multimodal transcripts, single-session SUD/SOP generation, Markdown revision diffs, and tokenized SME SMTP approval portals.
