import os
import re
import shutil
import secrets
import datetime
import time
import threading
from typing import Dict, Any, List, Optional
from fastapi import FastAPI, Request, Form, UploadFile, File, Depends, HTTPException, status, Response
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import engine, get_db, Base
from app.models import (
    User, Application, SessionModel, TranscriptSegment,
    Document, Revision, ApprovalRequest, AppSetting
)
from app.config import get_setting, set_setting, get_all_settings
from app.services.auth_service import (
    init_default_user, authenticate_user, create_user_session,
    get_current_user_from_token, destroy_user_session,
    get_user_permissions, hash_password, VALID_ROLES, ROLE_LABELS
)
from app.services.ingestion_service import (
    UPLOAD_DIR, FRAMES_DIR, extract_video_frames,
    download_video_url, download_from_google_drive,
    extract_gdrive_id, get_media_duration_seconds, format_seconds
)
from app.services.gemini_service import (
    test_gemini_connection, generate_multimodal_transcript,
    generate_system_understanding_document, generate_standard_operating_procedure,
    get_sample_demo_data, format_clean_full_transcript,
    generate_application_system_understanding_document,
    extract_relevant_topics_from_sessions,
    repair_and_parse_json_transcript,
    copilot_agent_edit
)
from app.services.mermaid_service import sanitize_markdown_mermaid
from app.services.diff_service import calculate_diff, format_diff_html
from app.services.smtp_service import (
    test_smtp_connection, send_sme_approval_email,
    send_approval_status_notification
)
from app.services.export_service import markdown_to_docx, markdown_to_pdf

# Initialize database schema
Base.metadata.create_all(bind=engine)

def ensure_schema_migrations():
    """Ensures SQLite columns that need to be nullable (like documents.session_id) have proper schema."""
    import sqlite3
    from app.database import DB_PATH
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        
        # Check documents schema
        c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='documents'")
        row = c.fetchone()
        if row and "session_id INTEGER NOT NULL" in row[0]:
            print("[Migration] Making documents.session_id nullable...")
            c.execute("PRAGMA foreign_keys=OFF;")
            c.execute("BEGIN TRANSACTION;")
            c.execute("""
                CREATE TABLE IF NOT EXISTS documents_migrated (
                    id INTEGER PRIMARY KEY,
                    session_id INTEGER,
                    application_id INTEGER,
                    doc_type VARCHAR(50) NOT NULL,
                    title VARCHAR(250) NOT NULL,
                    content TEXT NOT NULL,
                    version INTEGER DEFAULT 1,
                    status VARCHAR(50) DEFAULT 'draft',
                    created_at DATETIME,
                    updated_at DATETIME,
                    FOREIGN KEY(session_id) REFERENCES sessions (id),
                    FOREIGN KEY(application_id) REFERENCES applications (id)
                );
            """)
            c.execute("""
                INSERT INTO documents_migrated (id, session_id, application_id, doc_type, title, content, version, status, created_at, updated_at)
                SELECT id, session_id, application_id, doc_type, title, content, version, status, created_at, updated_at FROM documents;
            """)
            c.execute("DROP TABLE documents;")
            c.execute("ALTER TABLE documents_migrated RENAME TO documents;")
            c.execute("CREATE INDEX IF NOT EXISTS ix_documents_id ON documents (id);")
            conn.commit()
            c.execute("PRAGMA foreign_keys=ON;")

        # Check approval_requests schema
        c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='approval_requests'")
        row_appr = c.fetchone()
        if row_appr and "session_id INTEGER NOT NULL" in row_appr[0]:
            print("[Migration] Making approval_requests.session_id nullable...")
            c.execute("PRAGMA foreign_keys=OFF;")
            c.execute("BEGIN TRANSACTION;")
            c.execute("""
                CREATE TABLE IF NOT EXISTS approval_requests_migrated (
                    id INTEGER PRIMARY KEY,
                    document_id INTEGER NOT NULL,
                    session_id INTEGER,
                    application_id INTEGER,
                    token VARCHAR(100) NOT NULL UNIQUE,
                    sme_email VARCHAR(150) NOT NULL,
                    sme_name VARCHAR(150),
                    status VARCHAR(50) DEFAULT 'pending',
                    comments TEXT,
                    requested_by VARCHAR(100) DEFAULT 'System',
                    requested_at DATETIME,
                    responded_at DATETIME,
                    FOREIGN KEY(document_id) REFERENCES documents (id),
                    FOREIGN KEY(session_id) REFERENCES sessions (id),
                    FOREIGN KEY(application_id) REFERENCES applications (id)
                );
            """)
            c.execute("""
                INSERT INTO approval_requests_migrated (id, document_id, session_id, application_id, token, sme_email, sme_name, status, comments, requested_by, requested_at, responded_at)
                SELECT id, document_id, session_id, application_id, token, sme_email, sme_name, status, comments, requested_by, requested_at, responded_at FROM approval_requests;
            """)
            c.execute("DROP TABLE approval_requests;")
            c.execute("ALTER TABLE approval_requests_migrated RENAME TO approval_requests;")
            c.execute("CREATE INDEX IF NOT EXISTS ix_approval_requests_id ON approval_requests (id);")
            c.execute("CREATE INDEX IF NOT EXISTS ix_approval_requests_token ON approval_requests (token);")
            conn.commit()
            c.execute("PRAGMA foreign_keys=ON;")

        conn.close()
    except Exception as e:
        print(f"[Migration Warning] {e}")

ensure_schema_migrations()

# Create default admin user if not exists
with next(get_db()) as db:
    init_default_user(db)

app = FastAPI(title="LTSS Multimodal Documentation Tool", version="1.0.0")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
TEMPLATES_DIR = os.path.join(BASE_DIR, "app", "templates")

os.makedirs(STATIC_DIR, exist_ok=True)
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(FRAMES_DIR, exist_ok=True)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.globals["get_user_permissions"] = get_user_permissions
templates.env.globals["ROLE_LABELS"] = ROLE_LABELS

# Auth dependency
def get_current_user(request: Request):
    token = request.cookies.get("ltss_session")
    return get_current_user_from_token(token)

def require_auth(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_307_TEMPORARY_REDIRECT,
            headers={"Location": "/login"}
        )
    return user

def require_permission(request: Request, perm_key: str):
    user = require_auth(request)
    perms = get_user_permissions(user)
    if not perms.get(perm_key, False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Your role ({perms.get('role_label')}) does not have permission for this action."
        )
    return user

# ================= AUTHENTICATION ROUTES ================= #

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    user = get_current_user(request)
    if user:
        return RedirectResponse(url="/", status_code=302)
    return templates.TemplateResponse("login.html", {"request": request, "user": None, "error": None})

@app.post("/login")
async def login_action(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db)
):
    user = authenticate_user(db, username, password)
    if not user:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "user": None, "error": "Invalid username or password. Please try again."},
            status_code=400
        )
    token = create_user_session(user)
    response = RedirectResponse(url="/", status_code=302)
    response.set_cookie(key="ltss_session", value=token, httponly=True, max_age=86400 * 7)
    return response

@app.get("/logout")
async def logout_action(request: Request):
    token = request.cookies.get("ltss_session")
    destroy_user_session(token)
    response = RedirectResponse(url="/login", status_code=302)
    response.delete_cookie(key="ltss_session")
    return response

# ================= DASHBOARD & APPLICATIONS ================= #

@app.get("/", response_class=HTMLResponse)
@app.get("/workspaces", response_class=HTMLResponse)
async def dashboard(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    apps = db.query(Application).order_by(Application.created_at.desc()).all()
    total_sessions = db.query(SessionModel).count()
    total_docs = db.query(Document).count()
    pending_approvals = db.query(ApprovalRequest).filter(ApprovalRequest.status == "pending").count()

    return templates.TemplateResponse("dashboard.html", {
        "request": request,
        "user": user,
        "perms": get_user_permissions(user),
        "applications": apps,
        "total_sessions": total_sessions,
        "total_documents": total_docs,
        "pending_approvals": pending_approvals
    })

@app.post("/applications/create")
@app.post("/workspaces/create")
async def create_application(
    request: Request,
    name: str = Form(...),
    domain: Optional[str] = Form("General Enterprise"),
    sme_default_email: Optional[str] = Form(None),
    description: Optional[str] = Form(None),
    db: Session = Depends(get_db)
):
    require_permission(request, "can_create_workspace")
    new_app = Application(
        name=name.strip(),
        domain=domain.strip() if domain else "General Enterprise",
        sme_default_email=sme_default_email.strip() if sme_default_email else None,
        description=description.strip() if description else None
    )
    db.add(new_app)
    db.commit()
    db.refresh(new_app)
    return RedirectResponse(url=f"/applications/{new_app.id}", status_code=302)

@app.get("/applications/{app_id}", response_class=HTMLResponse)
@app.get("/workspaces/{app_id}", response_class=HTMLResponse)
async def application_detail(app_id: int, request: Request, tab: str = "sessions", db: Session = Depends(get_db)):
    user = require_auth(request)
    app_obj = db.query(Application).filter(Application.id == app_id).first()
    if not app_obj:
        raise HTTPException(status_code=404, detail="Workspace not found")

    # Fetch Workspace-level Master TUD/SUD if already generated
    app_sud = db.query(Document).filter(
        Document.application_id == app_obj.id,
        Document.doc_type == "SUD",
        Document.session_id.is_(None)
    ).first()
    if not app_sud:
        app_sud = db.query(Document).filter(
            Document.application_id == app_obj.id,
            Document.doc_type == "SUD"
        ).first()

    app_revisions = []
    latest_app_approval = None
    if app_sud:
        app_revisions = db.query(Revision).filter(Revision.document_id == app_sud.id).order_by(Revision.version.desc()).all()
        latest_app_approval = db.query(ApprovalRequest).filter(ApprovalRequest.document_id == app_sud.id).order_by(ApprovalRequest.requested_at.desc()).first()

    # Collect unique screenshots from all sessions for editor gallery
    app_screenshots = []
    seen_imgs = set()
    for s in app_obj.sessions:
        for seg in s.transcript_segments:
            if seg.image_path and seg.image_path not in seen_imgs:
                seen_imgs.add(seg.image_path)
                app_screenshots.append({
                    "image_path": seg.image_path,
                    "caption": seg.visual_summary or f"Frame from {s.name}"
                })

    return templates.TemplateResponse("application_detail.html", {
        "request": request,
        "user": user,
        "perms": get_user_permissions(user),
        "application": app_obj,
        "app_sud": app_sud,
        "app_revisions": app_revisions,
        "latest_app_approval": latest_app_approval,
        "app_screenshots": app_screenshots,
        "active_tab": tab
    })

@app.post("/applications/{app_id}/topics")
@app.post("/workspaces/{app_id}/topics")
async def extract_workspace_topics(
    app_id: int,
    data: dict,
    request: Request,
    db: Session = Depends(get_db)
):
    """Extracts relevant technical topics from selected session transcripts in the Workspace."""
    require_auth(request)
    app_obj = db.query(Application).filter(Application.id == app_id).first()
    if not app_obj:
        raise HTTPException(status_code=404, detail="Workspace not found")

    raw_ids = data.get("session_ids") or []
    try:
        session_ids = [int(x) for x in raw_ids]
    except Exception:
        session_ids = []

    sessions_data = []
    for s in app_obj.sessions:
        if session_ids and s.id not in session_ids:
            continue
        trans_doc = db.query(Document).filter(Document.session_id == s.id, Document.doc_type == "TRANSCRIPT").first()
        segments = db.query(TranscriptSegment).filter(TranscriptSegment.session_id == s.id).order_by(TranscriptSegment.order_idx).all()
        trans_text = trans_doc.content if trans_doc else "\n".join([f"{seg.speaker}: {seg.text}" for seg in segments])
        if trans_text.strip():
            sessions_data.append({
                "session_id": s.id,
                "name": s.name,
                "transcript_content": trans_text
            })

    if not sessions_data:
        return JSONResponse({"success": True, "topics": []})

    topics = extract_relevant_topics_from_sessions(app_obj.name, sessions_data)
    return JSONResponse({"success": True, "topics": topics})

@app.post("/applications/{app_id}/generate-sud")
@app.post("/workspaces/{app_id}/generate-tud")
async def generate_application_sud_action(
    app_id: int,
    request: Request,
    session_ids: List[int] = Form(...),
    include_transcripts: bool = Form(True),
    include_sops: bool = Form(True),
    selected_topics: Optional[List[str]] = Form(None),
    focus_topics: Optional[str] = Form(None),
    db: Session = Depends(get_db)
):
    user = require_permission(request, "can_generate_tud")
    app_obj = db.query(Application).filter(Application.id == app_id).first()
    if not app_obj:
        raise HTTPException(status_code=404, detail="Workspace not found")

    if not session_ids:
        raise HTTPException(status_code=400, detail="Please select at least one session to synthesize.")

    # Combine checked topic chips + custom topics text
    topic_parts = []
    if selected_topics:
        topic_parts.extend([t.strip() for t in selected_topics if t and t.strip()])
    if focus_topics and focus_topics.strip():
        topic_parts.append(focus_topics.strip())
    combined_focus_topics = ", ".join(dict.fromkeys(topic_parts))

    selected_sessions_data = []
    for sid in session_ids:
        s = db.query(SessionModel).filter(SessionModel.id == sid, SessionModel.application_id == app_obj.id).first()
        if not s:
            continue

        trans_doc = db.query(Document).filter(Document.session_id == s.id, Document.doc_type == "TRANSCRIPT").first()
        sop_doc = db.query(Document).filter(Document.session_id == s.id, Document.doc_type == "SOP").first()
        segments = db.query(TranscriptSegment).filter(TranscriptSegment.session_id == s.id).order_by(TranscriptSegment.order_idx).all()

        unique_imgs = []
        seen = set()
        for seg in segments:
            if seg.image_path and seg.image_path not in seen:
                seen.add(seg.image_path)
                unique_imgs.append({
                    "image_path": seg.image_path,
                    "timestamp_formatted": seg.timestamp_formatted,
                    "visual_summary": seg.visual_summary or f"Session screen from {s.name}"
                })

        # Also inspect frames folder for any additional keyframes
        s_frames_dir = os.path.join(FRAMES_DIR, str(s.id))
        if os.path.exists(s_frames_dir):
            for fn in sorted(os.listdir(s_frames_dir))[:15]:
                if fn.endswith(('.jpg', '.jpeg', '.png')):
                    rel = f"/static/frames/{s.id}/{fn}"
                    if rel not in seen:
                        seen.add(rel)
                        unique_imgs.append({
                            "image_path": rel,
                            "timestamp_formatted": "00:00",
                            "visual_summary": f"Keyframe from {s.name}"
                        })

        trans_text = ""
        if include_transcripts:
            trans_text = trans_doc.content if trans_doc else "\n".join([f"[{seg.timestamp_formatted}] {seg.speaker}: {seg.text}" for seg in segments])
        
        sop_text = ""
        if include_sops and sop_doc:
            sop_text = sop_doc.content

        selected_sessions_data.append({
            "session_id": s.id,
            "name": s.name,
            "sme_name": s.sme_name or "Domain Specialist",
            "transcript_content": trans_text,
            "sop_content": sop_text,
            "visual_screenshots": unique_imgs
        })

    if not selected_sessions_data:
        raise HTTPException(status_code=400, detail="No session data found for the selected sessions.")

    # Synthesize Master Workspace TUD strictly for selected relevant topics
    sud_content = generate_application_system_understanding_document(
        app_name=app_obj.name,
        app_description=app_obj.description,
        selected_sessions=selected_sessions_data,
        focus_topics=combined_focus_topics,
        sme_lead=app_obj.sme_default_email or (selected_sessions_data[0].get("sme_name") if selected_sessions_data else None)
    )
    sud_content = sanitize_markdown_mermaid(sud_content)

    # Save or update Workspace-level TUD/SUD Document
    app_sud = db.query(Document).filter(
        Document.application_id == app_obj.id,
        Document.doc_type == "SUD",
        Document.session_id.is_(None)
    ).first()

    if not app_sud:
        app_sud = Document(
            application_id=app_obj.id,
            session_id=None,
            doc_type="SUD",
            title=f"Technical Understanding Document: {app_obj.name}",
            content=sud_content,
            version=1,
            status="draft"
        )
        db.add(app_sud)
        db.commit()
        db.refresh(app_sud)
    else:
        app_sud.title = f"Technical Understanding Document: {app_obj.name}"
        app_sud.content = sud_content
        app_sud.version += 1
        db.commit()

    rev = Revision(
        document_id=app_sud.id,
        version=app_sud.version,
        content=sud_content,
        author=user.get("full_name") or user.get("username") or "Gemini AI Architect",
        change_summary=f"Synthesized Technical Understanding Document across {len(selected_sessions_data)} sessions" + (f" (Topics: {combined_focus_topics[:120]})" if combined_focus_topics else "")
    )
    db.add(rev)
    db.commit()

    return RedirectResponse(url=f"/applications/{app_obj.id}?tab=sud", status_code=302)

@app.post("/applications/{app_id}/delete")
@app.post("/workspaces/{app_id}/delete")
async def delete_application(app_id: int, request: Request, db: Session = Depends(get_db)):
    require_permission(request, "can_delete_workspace")
    app_obj = db.query(Application).filter(Application.id == app_id).first()
    if app_obj:
        db.delete(app_obj)
        db.commit()
    return RedirectResponse(url="/", status_code=302)

# ================= SESSIONS & INGESTION ================= #

@app.post("/applications/{app_id}/sessions/create")
@app.post("/workspaces/{app_id}/sessions/create")
async def create_session(
    app_id: int,
    request: Request,
    name: str = Form(...),
    duration: Optional[str] = Form(None),
    sme_name: Optional[str] = Form(None),
    sme_email: str = Form(...),
    source_type: str = Form("manual_upload"),
    source_url: Optional[str] = Form(None),
    media_file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db)
):
    require_permission(request, "can_create_session")
    app_obj = db.query(Application).filter(Application.id == app_id).first()
    if not app_obj:
        raise HTTPException(status_code=404, detail="Workspace not found")

    session_obj = SessionModel(
        application_id=app_id,
        name=name.strip(),
        duration=duration.strip() if duration else "Auto-detect",
        sme_name=sme_name.strip() if sme_name else None,
        sme_email=sme_email.strip(),
        source_type=source_type,
        source_url=source_url.strip() if source_url else None,
        status="uploaded"
    )
    db.add(session_obj)
    db.commit()
    db.refresh(session_obj)

    saved_file_path = None
    file_name = None

    # Handle Ingestion based on source_type
    try:
        if source_type == "manual_upload" and media_file and media_file.filename:
            file_name = f"session_{session_obj.id}_{media_file.filename}"
            saved_file_path = os.path.join(UPLOAD_DIR, file_name)
            with open(saved_file_path, "wb") as f:
                shutil.copyfileobj(media_file.file, f)
            
            # calculate duration if auto
            if not duration or duration == "Auto-detect":
                dur_sec = get_media_duration_seconds(saved_file_path)
                if dur_sec > 0:
                    session_obj.duration = format_seconds(dur_sec)

        elif source_type == "gdrive" and source_url:
            file_id = extract_gdrive_id(source_url)
            if file_id:
                file_name = f"session_{session_obj.id}_gdrive.mp4"
                saved_file_path = os.path.join(UPLOAD_DIR, file_name)
                download_from_google_drive(file_id, saved_file_path)
                dur_sec = get_media_duration_seconds(saved_file_path)
                if dur_sec > 0:
                    session_obj.duration = format_seconds(dur_sec)

        elif source_type == "url" and source_url:
            saved_file_path, file_name, dur_sec = download_video_url(source_url, session_obj.id)
            if dur_sec > 0:
                session_obj.duration = format_seconds(dur_sec)

        if saved_file_path and os.path.exists(saved_file_path):
            session_obj.file_path = saved_file_path
            session_obj.file_name = file_name
            session_obj.file_size = os.path.getsize(saved_file_path)

        db.commit()
    except Exception as e:
        print(f"Error ingesting session media: {e}")
        session_obj.error_message = str(e)
        db.commit()

    return RedirectResponse(url=f"/sessions/{session_obj.id}", status_code=302)

@app.post("/sessions/{session_id}/upload-media")
async def upload_session_media(
    session_id: int,
    request: Request,
    source_type: str = Form("manual_upload"),
    source_url: Optional[str] = Form(None),
    media_file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db)
):
    """Upload or replace video/audio media directly inside an existing session."""
    require_permission(request, "can_create_session")
    sess = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")

    sess.source_type = source_type
    sess.source_url = source_url.strip() if source_url else None
    sess.error_message = None

    saved_file_path = None
    file_name = None
    try:
        if source_type == "manual_upload" and media_file and media_file.filename:
            file_name = f"session_{sess.id}_{media_file.filename}"
            saved_file_path = os.path.join(UPLOAD_DIR, file_name)
            with open(saved_file_path, "wb") as f:
                shutil.copyfileobj(media_file.file, f)
            dur_sec = get_media_duration_seconds(saved_file_path)
            if dur_sec > 0:
                sess.duration = format_seconds(dur_sec)
        elif source_type == "gdrive" and source_url:
            file_id = extract_gdrive_id(source_url)
            if file_id:
                file_name = f"session_{sess.id}_gdrive.mp4"
                saved_file_path = os.path.join(UPLOAD_DIR, file_name)
                download_from_google_drive(file_id, saved_file_path)
                dur_sec = get_media_duration_seconds(saved_file_path)
                if dur_sec > 0:
                    sess.duration = format_seconds(dur_sec)
        elif source_type == "url" and source_url:
            saved_file_path, file_name, dur_sec = download_video_url(source_url, sess.id)
            if dur_sec > 0:
                sess.duration = format_seconds(dur_sec)

        if saved_file_path and os.path.exists(saved_file_path):
            sess.file_path = saved_file_path
            sess.file_name = file_name
            sess.file_size = os.path.getsize(saved_file_path)
            sess.status = "uploaded"
        db.commit()
    except Exception as e:
        print(f"Error updating session media: {e}")
        sess.error_message = str(e)
        db.commit()

    return RedirectResponse(url=f"/sessions/{sess.id}", status_code=302)

@app.post("/applications/{app_id}/sessions/demo")
@app.post("/workspaces/{app_id}/sessions/demo")
async def create_demo_session(app_id: int, request: Request, db: Session = Depends(get_db)):
    require_permission(request, "can_create_session")
    app_obj = db.query(Application).filter(Application.id == app_id).first()
    if not app_obj:
        raise HTTPException(status_code=404, detail="Workspace not found")

    session_name = f"Session {len(app_obj.sessions) + 1}: Architecture & Core Flow Walkthrough"
    sme_email = app_obj.sme_default_email or "alex.vance@enterprise-sample.com"
    sme_name = "Alex Vance (Lead Architect)"

    session_obj = SessionModel(
        application_id=app_id,
        name=session_name,
        duration="45 mins",
        sme_name=sme_name,
        sme_email=sme_email,
        source_type="url",
        source_url="https://drive.google.com/sample_kt_session_recording.mp4",
        status="transcribed"
    )
    db.add(session_obj)
    db.commit()
    db.refresh(session_obj)

    # Populate sample multimodal segments and documents
    demo_data = get_sample_demo_data(app_obj.name, session_name, sme_name)

    # Add segments
    for idx, seg in enumerate(demo_data["transcript_segments"]):
        ts_seg = TranscriptSegment(
            session_id=session_obj.id,
            timestamp_seconds=seg["timestamp_seconds"],
            timestamp_formatted=seg["timestamp_formatted"],
            speaker=seg["speaker"],
            text=seg["text"],
            visual_summary=seg["visual_summary"],
            image_path=f"https://picsum.photos/seed/arch_{session_obj.id}_{idx}/640/360",
            order_idx=idx
        )
        db.add(ts_seg)

    # Add SUD Document
    sud_doc = Document(
        session_id=session_obj.id,
        doc_type="SUD",
        title=f"System Understanding Document: {app_obj.name}",
        content=demo_data["sud_content"],
        version=1,
        status="draft"
    )
    db.add(sud_doc)
    db.commit()
    db.refresh(sud_doc)

    # Initial Revision for SUD
    rev_sud = Revision(
        document_id=sud_doc.id,
        version=1,
        content=demo_data["sud_content"],
        author="Gemini AI (Multimodal Pipeline)",
        change_summary="Initial auto-generation from session video & transcript"
    )
    db.add(rev_sud)

    # Add SOP Document
    sop_doc = Document(
        session_id=session_obj.id,
        doc_type="SOP",
        title=f"Standard Operating Procedure: Maintenance & Failover ({app_obj.name})",
        content=demo_data["sop_content"],
        version=1,
        status="draft"
    )
    db.add(sop_doc)
    db.commit()
    db.refresh(sop_doc)

    # Initial Revision for SOP
    rev_sop = Revision(
        document_id=sop_doc.id,
        version=1,
        content=demo_data["sop_content"],
        author="Gemini AI (Multimodal Pipeline)",
        change_summary="Initial auto-generation of operational runbook"
    )
    db.add(rev_sop)

    # Initial approval request
    token = secrets.token_urlsafe(24)
    approval = ApprovalRequest(
        document_id=sud_doc.id,
        session_id=session_obj.id,
        token=token,
        sme_email=sme_email,
        sme_name=sme_name,
        status="pending",
        requested_by="System Administrator"
    )
    db.add(approval)
    session_obj.status = "pending_approval"

    db.commit()
    return RedirectResponse(url=f"/sessions/{session_obj.id}", status_code=302)

def ensure_transcript_document(db: Session, sess: SessionModel) -> Optional[Document]:
    trans_doc = db.query(Document).filter(Document.session_id == sess.id, Document.doc_type == "TRANSCRIPT").first()
    if not trans_doc and sess.transcript_segments:
        md_lines = [
            f"# Master Video Transcript: {sess.name}\n",
            f"**Application:** {sess.application.name}  ",
            f"**Session:** {sess.name}  ",
            f"**Designated SME:** {sess.sme_name or 'SME'} ({sess.sme_email or 'Unassigned'})  ",
            f"**Duration:** {sess.duration or 'Auto-detect'}  \n",
            "---\n",
            "## Timestamped Dialogue & Visual Index\n"
        ]
        for seg in sess.transcript_segments:
            md_lines.append(f"### [{seg.timestamp_formatted}] {seg.speaker}\n")
            if seg.image_path:
                caption = f"Snapshot [{seg.timestamp_formatted}]: {seg.visual_summary}" if seg.visual_summary else f"Video Frame [{seg.timestamp_formatted}]"
                md_lines.append(f"![{caption}]({seg.image_path})\n")
            if seg.visual_summary:
                md_lines.append(f"> **Visual Observation:** {seg.visual_summary}\n")
            md_lines.append(f"{seg.text}\n")
            
        trans_doc = Document(
            session_id=sess.id,
            doc_type="TRANSCRIPT",
            title=f"Master Transcript: {sess.name}",
            content="\n".join(md_lines),
            version=1,
            status="draft"
        )
        db.add(trans_doc)
        db.commit()
        db.refresh(trans_doc)
    return trans_doc

@app.get("/sessions/{session_id}", response_class=HTMLResponse)
async def session_detail(session_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_auth(request)
    sess = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")

    transcript_doc = ensure_transcript_document(db, sess)
    sud_doc = db.query(Document).filter(Document.session_id == session_id, Document.doc_type == "SUD").first()
    sop_doc = db.query(Document).filter(Document.session_id == session_id, Document.doc_type == "SOP").first()
    
    revisions = []
    if transcript_doc:
        revisions.extend(transcript_doc.revisions)
    if sud_doc:
        revisions.extend(sud_doc.revisions)
    if sop_doc:
        revisions.extend(sop_doc.revisions)
    revisions.sort(key=lambda r: r.created_at, reverse=True)

    latest_approval = db.query(ApprovalRequest).filter(ApprovalRequest.session_id == session_id).order_by(ApprovalRequest.requested_at.desc()).first()

    return templates.TemplateResponse("session_detail.html", {
        "request": request,
        "user": user,
        "perms": get_user_permissions(user),
        "session": sess,
        "transcript_doc": transcript_doc,
        "sud_doc": sud_doc,
        "sop_doc": sop_doc,
        "revisions": revisions,
        "latest_approval": latest_approval
    })

@app.post("/sessions/{session_id}/delete")
async def delete_session(session_id: int, request: Request, db: Session = Depends(get_db)):
    require_permission(request, "can_delete_session")
    sess = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if sess:
        app_id = sess.application_id
        db.delete(sess)
        db.commit()
        return RedirectResponse(url=f"/applications/{app_id}", status_code=302)
    return RedirectResponse(url="/", status_code=302)

# ================= AI MULTIMODAL EXTRACTION & LIVE PROGRESS TRACKER ================= #

PROCESSING_PROGRESS: Dict[int, Dict[str, Any]] = {}

def set_processing_progress(session_id: int, stage: int, stage_name: str, details: str, percent: int, error: Optional[str] = None):
    now = time.time()
    existing = PROCESSING_PROGRESS.get(session_id, {})
    start = existing.get("start_time", now)
    PROCESSING_PROGRESS[session_id] = {
        "status": "error" if error else ("completed" if percent >= 100 else "processing"),
        "stage": stage,
        "stage_name": stage_name,
        "details": details,
        "percent": percent,
        "start_time": start,
        "elapsed_seconds": int(now - start),
        "error": error
    }

def execute_ai_pipeline(session_id: int):
    """
    Executes the full multimodal extraction, transcription, and document generation
    pipeline in the background with fine-grained real-time progress updates.
    """
    with next(get_db()) as db:
        sess = db.query(SessionModel).filter(SessionModel.id == session_id).first()
        if not sess:
            return

        try:
            set_processing_progress(session_id, 1, "Visual Frame Capture", "Checking media file and initializing pipeline...", 5)

            # Step 1: Download from URL if needed
            if (not sess.file_path or not os.path.exists(sess.file_path)) and sess.source_url:
                try:
                    set_processing_progress(session_id, 1, "Media Ingestion", f"Downloading recording from {sess.source_type}...", 10)
                    if sess.source_type == "url":
                        saved_file_path, file_name, dur_sec = download_video_url(sess.source_url, sess.id)
                        sess.file_path = saved_file_path
                        sess.file_name = file_name
                        if dur_sec > 0:
                            sess.duration = format_seconds(dur_sec)
                        db.commit()
                    elif sess.source_type == "gdrive":
                        file_id = extract_gdrive_id(sess.source_url)
                        if file_id:
                            file_name = f"session_{sess.id}_gdrive.mp4"
                            saved_file_path = os.path.join(UPLOAD_DIR, file_name)
                            download_from_google_drive(file_id, saved_file_path)
                            sess.file_path = saved_file_path
                            sess.file_name = file_name
                            dur_sec = get_media_duration_seconds(saved_file_path)
                            if dur_sec > 0:
                                sess.duration = format_seconds(dur_sec)
                            db.commit()
                except Exception as e:
                    print(f"[Ingestion] Error downloading media from URL: {e}")
                    sess.status = "error"
                    sess.error_message = f"Failed to download video from URL: {e}"
                    db.commit()
                    set_processing_progress(session_id, 1, "Media Download Failed", str(e), 0, error=str(e))
                    return

            if not sess.file_path or not os.path.exists(sess.file_path):
                err = "No recording file found for this session. Please upload a video or provide a valid video URL."
                sess.status = "error"
                sess.error_message = err
                db.commit()
                set_processing_progress(session_id, 1, "File Error", err, 0, error=err)
                return

            # Stage 1: Extract frames from video
            set_processing_progress(session_id, 1, "Visual Frame Capture", "Extracting high-resolution visual frames with OpenCV...", 15)
            frames = extract_video_frames(sess.file_path, session_id=sess.id)
            set_processing_progress(session_id, 1, "Visual Frame Capture", f"Extracted {len(frames)} visual frames at regular intervals.", 25)

            # Stage 2: Call Gemini for Multimodal Transcript
            set_processing_progress(session_id, 2, "Multimodal Transcription", "Uploading media to Google Gemini File API and transcribing...", 35)
            transcript_segments = generate_multimodal_transcript(
                file_path=sess.file_path,
                sme_name=sess.sme_name,
                session_name=sess.name
            )
            set_processing_progress(session_id, 2, "Multimodal Transcription", f"Received {len(transcript_segments)} dialogue segments. Aligning video frames...", 55)

            # Clear existing segments
            db.query(TranscriptSegment).filter(TranscriptSegment.session_id == sess.id).delete()

            # Combine segments with nearest extracted frames without visual duplication
            full_transcript_text = []
            visual_frames_for_ai = []
            seen_ai_images = set()
            last_assigned_image = None

            md_transcript_lines = [
                f"# Master Video Transcript: {sess.name}\n",
                f"**Application:** {sess.application.name}  ",
                f"**Session:** {sess.name}  ",
                f"**Subject Matter Expert (SME):** {sess.sme_name or 'SME'} ({sess.sme_email or 'Unassigned'})  ",
                f"**Duration:** {sess.duration or 'Auto-detect'}  \n",
                "---\n",
                "## Timestamped Dialogue & Visual Index\n"
            ]

            # Unpack any segments containing raw JSON
            unpacked_segs = []
            for seg in transcript_segments:
                t_str = str(seg.get("text", "")).strip()
                if "timestamp_seconds" in t_str and ("[" in t_str or "{" in t_str):
                    recovered = repair_and_parse_json_transcript(t_str, sess.sme_name or "SME")
                    if recovered:
                        unpacked_segs.extend(recovered)
                        continue
                unpacked_segs.append(seg)
            transcript_segments = unpacked_segs

            for idx, seg in enumerate(transcript_segments):
                ts_sec = float(seg.get("timestamp_seconds", 0.0))
                ts_fmt = seg.get("timestamp_formatted", format_seconds(ts_sec))
                spk = seg.get("speaker", sess.sme_name or "SME")
                txt = seg.get("text", "")
                vis = seg.get("visual_summary", "")

                matched_img = None
                if frames:
                    # Find candidate frames close to this timestamp (within 20 seconds)
                    candidates = [f for f in frames if abs(f["timestamp_seconds"] - ts_sec) <= 20.0]
                    if candidates:
                        closest = min(candidates, key=lambda f: abs(f["timestamp_seconds"] - ts_sec))
                        # Deduplicate: only attach image if it is a NEW visual screen/slide
                        if closest["image_path"] != last_assigned_image:
                            matched_img = closest["image_path"]
                            last_assigned_image = matched_img

                ts_record = TranscriptSegment(
                    session_id=sess.id,
                    timestamp_seconds=ts_sec,
                    timestamp_formatted=ts_fmt,
                    speaker=spk,
                    text=txt,
                    visual_summary=vis,
                    image_path=matched_img,
                    order_idx=idx
                )
                db.add(ts_record)
                full_transcript_text.append(f"[{ts_record.timestamp_formatted}] {ts_record.speaker}: {ts_record.text}")

                # Build visual context for AI (guaranteeing unique frames)
                if matched_img and matched_img not in seen_ai_images:
                    seen_ai_images.add(matched_img)
                    visual_frames_for_ai.append({
                        "image_path": matched_img,
                        "timestamp_formatted": ts_record.timestamp_formatted,
                        "visual_summary": vis or "Video screen capture"
                    })

                # Append to Master Transcript markdown (only embed image if matched_img is present!)
                md_transcript_lines.append(f"### [{ts_fmt}] {spk}\n")
                if matched_img:
                    caption = f"Screen [{ts_fmt}]: {vis}" if vis else f"Frame [{ts_fmt}]"
                    md_transcript_lines.append(f"![{caption}]({matched_img})\n")
                if vis:
                    md_transcript_lines.append(f"> **Visual Observation:** {vis}\n")
                md_transcript_lines.append(f"{txt}\n")

            # Add any other keyframes captured that were not matched to transcript
            for f in frames:
                if f["image_path"] not in seen_ai_images:
                    seen_ai_images.add(f["image_path"])
                    visual_frames_for_ai.append({
                        "image_path": f["image_path"],
                        "timestamp_formatted": f["timestamp_formatted"],
                        "visual_summary": f"Keyframe at {f['timestamp_formatted']}"
                    })

            # Format clean, full-length technical transcript with embedded screenshots (no fragmented micro-timestamps)
            set_processing_progress(session_id, 3, "Narrative Transcript Synthesis", "Formatting full-length technical transcript with visual demonstrations...", 80)
            trans_doc_content = format_clean_full_transcript(
                app_name=sess.application.name,
                session_name=sess.name,
                sme_name=sess.sme_name,
                sme_email=sess.sme_email,
                duration=sess.duration,
                transcript_segments=transcript_segments,
                frames=frames
            )
            trans_doc = db.query(Document).filter(Document.session_id == sess.id, Document.doc_type == "TRANSCRIPT").first()
            if not trans_doc:
                trans_doc = Document(
                    session_id=sess.id,
                    application_id=sess.application_id,
                    doc_type="TRANSCRIPT",
                    title=f"Master Transcript: {sess.name}",
                    content=trans_doc_content,
                    version=1,
                    status="draft"
                )
                db.add(trans_doc)
            else:
                trans_doc.content = trans_doc_content
                trans_doc.version += 1
            db.commit()

            sess.status = "transcribed"
            sess.error_message = None
            db.commit()

            set_processing_progress(session_id, 3, "Complete", "Full-length Master Transcript & Visual Demonstration Index ready!", 100)

        except Exception as e:
            print(f"Error during AI processing: {e}")
            sess.status = "error"
            sess.error_message = str(e)
            db.commit()
            set_processing_progress(session_id, 0, "Error", str(e), 0, error=str(e))

@app.post("/sessions/{session_id}/generate-sop")
async def generate_session_sop_action(session_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_permission(request, "can_generate_sop")
    sess = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")

    segments = db.query(TranscriptSegment).filter(TranscriptSegment.session_id == sess.id).order_by(TranscriptSegment.order_idx).all()
    trans_doc = db.query(Document).filter(Document.session_id == sess.id, Document.doc_type == "TRANSCRIPT").first()
    if not segments and not (trans_doc and trans_doc.content):
        raise HTTPException(status_code=400, detail="Please transcribe the session before generating the technical SOP.")

    combined_text = trans_doc.content if (trans_doc and trans_doc.content) else "\n".join([f"[{s.timestamp_formatted}] {s.speaker}: {s.text}" for s in segments])

    visual_frames_for_ai = []
    seen = set()
    for s in segments:
        if s.image_path and s.image_path not in seen:
            seen.add(s.image_path)
            visual_frames_for_ai.append({
                "image_path": s.image_path,
                "timestamp_formatted": s.timestamp_formatted,
                "visual_summary": s.visual_summary or "Console / Operational screen"
            })

    s_frames_dir = os.path.join(FRAMES_DIR, str(sess.id))
    if os.path.exists(s_frames_dir):
        for fn in sorted(os.listdir(s_frames_dir))[:15]:
            if fn.endswith(('.jpg', '.jpeg', '.png')):
                rel = f"/static/frames/{sess.id}/{fn}"
                if rel not in seen:
                    seen.add(rel)
                    visual_frames_for_ai.append({
                        "image_path": rel,
                        "timestamp_formatted": "00:00",
                        "visual_summary": f"Keyframe from {sess.name}"
                    })

    sop_content = generate_standard_operating_procedure(
        transcript_text=combined_text,
        app_name=sess.application.name,
        session_name=sess.name,
        sme_name=sess.sme_name,
        visual_frames=visual_frames_for_ai
    )
    sop_content = sanitize_markdown_mermaid(sop_content)

    sop_doc = db.query(Document).filter(Document.session_id == sess.id, Document.doc_type == "SOP").first()
    if not sop_doc:
        sop_doc = Document(
            session_id=sess.id,
            application_id=sess.application_id,
            doc_type="SOP",
            title=f"Standard Operating Procedure: {sess.name}",
            content=sop_content,
            version=1,
            status="draft"
        )
        db.add(sop_doc)
        db.commit()
        db.refresh(sop_doc)
    else:
        sop_doc.content = sop_content
        sop_doc.version += 1
        db.commit()

    rev_sop = Revision(
        document_id=sop_doc.id,
        version=sop_doc.version,
        content=sop_content,
        author=user.get("full_name") or user.get("username") or "Gemini AI",
        change_summary="Generated actionable technical SOP runbook with operational flowcharts and troubleshooting decision trees"
    )
    db.add(rev_sop)
    db.commit()

    return RedirectResponse(url=f"/sessions/{sess.id}?tab=sopTab", status_code=302)

@app.post("/sessions/{session_id}/process")
async def process_session_ai(session_id: int, request: Request, db: Session = Depends(get_db)):
    require_permission(request, "can_process_ai")
    sess = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")

    gemini_key = get_setting("gemini_api_key")
    if not gemini_key:
        sess.status = "error"
        sess.error_message = "Google Gemini API Key is not configured. Please set it in Settings."
        db.commit()
        if request.headers.get("accept") == "application/json" or request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JSONResponse({"status": "error", "error": sess.error_message}, status_code=400)
        return RedirectResponse(url=f"/sessions/{session_id}", status_code=302)

    sess.status = "processing"
    sess.error_message = None
    db.commit()

    set_processing_progress(session_id, 1, "Initializing Pipeline", "Starting video extraction and visual processing...", 5)

    # Launch processing in background thread
    threading.Thread(target=execute_ai_pipeline, args=(session_id,), daemon=True).start()

    if request.headers.get("accept") == "application/json" or request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JSONResponse({"status": "processing", "session_id": session_id})
    return RedirectResponse(url=f"/sessions/{session_id}", status_code=302)

@app.get("/sessions/{session_id}/progress")
async def get_session_progress(session_id: int, request: Request, db: Session = Depends(get_db)):
    require_auth(request)
    prog = PROCESSING_PROGRESS.get(session_id)
    if not prog:
        sess = db.query(SessionModel).filter(SessionModel.id == session_id).first()
        if sess and sess.status == "transcribed":
            return JSONResponse({
                "status": "completed",
                "stage": 4,
                "stage_name": "Completed",
                "details": "All documents generated and ready.",
                "percent": 100,
                "elapsed_seconds": 0,
                "error": None
            })
        elif sess and sess.status == "error":
            return JSONResponse({
                "status": "error",
                "stage": 0,
                "stage_name": "Error",
                "details": sess.error_message or "An error occurred during extraction.",
                "percent": 0,
                "elapsed_seconds": 0,
                "error": sess.error_message
            })
        else:
            return JSONResponse({
                "status": "idle",
                "stage": 0,
                "stage_name": "Idle",
                "details": "No processing active.",
                "percent": 0,
                "elapsed_seconds": 0,
                "error": None
            })

    elapsed = int(time.time() - prog.get("start_time", time.time()))
    prog_copy = dict(prog)
    prog_copy["elapsed_seconds"] = elapsed
    return JSONResponse(prog_copy)

@app.post("/sessions/{session_id}/generate-demo")
async def generate_demo_action(session_id: int, request: Request, db: Session = Depends(get_db)):
    require_permission(request, "can_process_ai")
    sess = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")

    demo_data = get_sample_demo_data(sess.application.name, sess.name, sess.sme_name or "Alex Vance")

    # Clear existing segments
    db.query(TranscriptSegment).filter(TranscriptSegment.session_id == sess.id).delete()

    for idx, seg in enumerate(demo_data["transcript_segments"]):
        ts_seg = TranscriptSegment(
            session_id=sess.id,
            timestamp_seconds=seg["timestamp_seconds"],
            timestamp_formatted=seg["timestamp_formatted"],
            speaker=seg["speaker"],
            text=seg["text"],
            visual_summary=seg["visual_summary"],
            image_path=f"https://picsum.photos/seed/kt_{sess.id}_{idx}/640/360",
            order_idx=idx
        )
        db.add(ts_seg)

    # SUD
    demo_sud = sanitize_markdown_mermaid(demo_data["sud_content"])
    sud_doc = db.query(Document).filter(Document.session_id == sess.id, Document.doc_type == "SUD").first()
    if not sud_doc:
        sud_doc = Document(
            session_id=sess.id,
            doc_type="SUD",
            title=f"System Understanding Document: {sess.application.name}",
            content=demo_sud,
            version=1,
            status="draft"
        )
        db.add(sud_doc)
        db.commit()
        db.refresh(sud_doc)
    else:
        sud_doc.content = demo_sud
        sud_doc.version += 1
        db.commit()

    rev = Revision(
        document_id=sud_doc.id,
        version=sud_doc.version,
        content=demo_sud,
        author="Gemini AI (Demo Pipeline)",
        change_summary="Generated rich architecture & data flows"
    )
    db.add(rev)

    # SOP
    demo_sop = sanitize_markdown_mermaid(demo_data["sop_content"])
    sop_doc = db.query(Document).filter(Document.session_id == sess.id, Document.doc_type == "SOP").first()
    if not sop_doc:
        sop_doc = Document(
            session_id=sess.id,
            doc_type="SOP",
            title=f"Standard Operating Procedure: {sess.name}",
            content=demo_sop,
            version=1,
            status="draft"
        )
        db.add(sop_doc)
        db.commit()
        db.refresh(sop_doc)
    else:
        sop_doc.content = demo_sop
        sop_doc.version += 1
        db.commit()

    rev_sop = Revision(
        document_id=sop_doc.id,
        version=sop_doc.version,
        content=demo_sop,
        author="Gemini AI (Demo Pipeline)",
        change_summary="Generated operational SOP runbook"
    )
    db.add(rev_sop)

    sess.status = "transcribed"
    db.commit()
    return RedirectResponse(url=f"/sessions/{sess.id}", status_code=302)

# ================= DOCUMENT EDITING & SME APPROVAL ================= #

@app.post("/documents/{doc_id}/update")
async def update_document_content(
    doc_id: int,
    request: Request,
    content: str = Form(...),
    change_notes: str = Form(...),
    db: Session = Depends(get_db)
):
    user = require_permission(request, "can_edit_docs")
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    old_content = doc.content
    new_content = sanitize_markdown_mermaid(content)

    # Calculate unified diff
    diff_data = calculate_diff(old_content, new_content)

    doc.version += 1
    doc.content = new_content
    doc.status = "pending_approval"

    rev = Revision(
        document_id=doc.id,
        version=doc.version,
        content=new_content,
        author=user.get("full_name") or user.get("username") or "Editor",
        change_summary=change_notes.strip() or diff_data.get("summary") or "Manual document edit",
        diff_content=diff_data.get("diff_text", "")
    )
    db.add(rev)

    # Determine application and session details
    if doc.session:
        app_name = doc.session.application.name
        session_name = doc.session.name
        sme_email = doc.session.sme_email
        sme_name = doc.session.sme_name
        doc.session.status = "pending_approval"
        redirect_url = f"/sessions/{doc.session_id}"
    elif doc.application:
        app_name = doc.application.name
        session_name = "Workspace Technical Understanding Document (TUD)"
        sme_email = doc.application.sme_default_email or "sme@enterprise.com"
        sme_name = f"{doc.application.name} Lead SME"
        redirect_url = f"/applications/{doc.application_id}?tab=sud"
    else:
        app_name = "Workspace"
        session_name = "Master Document"
        sme_email = "sme@enterprise.com"
        sme_name = "Technical Authority"
        redirect_url = "/"

    # Create new Approval Request with unique token
    token = secrets.token_urlsafe(32)
    approval = ApprovalRequest(
        document_id=doc.id,
        session_id=doc.session_id,
        application_id=doc.application_id or (doc.session.application_id if doc.session else None),
        token=token,
        sme_email=sme_email,
        sme_name=sme_name,
        status="pending",
        requested_by=user.get("full_name") or user.get("username")
    )
    db.add(approval)
    db.commit()

    # Trigger SMTP email to SME
    base_url = get_setting("base_url", "http://localhost:8000")
    review_url = f"{base_url}/review/{token}"
    
    send_result = send_sme_approval_email(
        sme_email=sme_email,
        sme_name=sme_name or "SME",
        app_name=app_name,
        session_name=session_name,
        doc_title=doc.title,
        doc_type=doc.doc_type,
        version=doc.version,
        change_summary=change_notes.strip() or diff_data["summary"],
        notes=f"Change recorded by {user.get('full_name') or user.get('username')}.",
        review_url=review_url
    )
    print(f"[SMTP Workflow] Email dispatch status: {send_result}")

    return RedirectResponse(url=redirect_url, status_code=302)

# ================= AI COPILOT ARTIFACT EDITOR ================= #

@app.post("/documents/{doc_id}/copilot-chat")
async def document_copilot_chat(
    doc_id: int,
    data: dict,
    request: Request,
    db: Session = Depends(get_db)
):
    user = require_permission(request, "can_use_copilot")
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    instruction = (data.get("instruction") or data.get("user_message") or data.get("message") or data.get("prompt") or "").strip()
    if not instruction:
        raise HTTPException(status_code=400, detail="Please provide an editing instruction for the AI Copilot.")

    chat_history = data.get("chat_history", [])
    current_content = (data.get("current_content") or doc.content or "").strip()

    # Assemble contextual metadata and available screenshots
    app_name = ""
    sess_name = ""
    screenshots = []

    if doc.application:
        app_name = doc.application.name
        for s in doc.application.sessions:
            for seg in s.transcript_segments:
                if seg.image_path and not any(x.get("path") == seg.image_path for x in screenshots):
                    screenshots.append({"path": seg.image_path, "caption": seg.visual_summary or f"Screenshot {seg.timestamp_formatted}"})
    elif doc.session:
        app_name = doc.session.application.name if doc.session.application else ""
        sess_name = doc.session.name
        for seg in doc.session.transcript_segments:
            if seg.image_path and not any(x.get("path") == seg.image_path for x in screenshots):
                screenshots.append({"path": seg.image_path, "caption": seg.visual_summary or f"Screenshot {seg.timestamp_formatted}"})

    context_info = {
        "app_name": app_name,
        "session_name": sess_name,
        "screenshots": screenshots
    }

    try:
        copilot_res = copilot_agent_edit(
            doc_title=doc.title,
            doc_type=doc.doc_type,
            current_content=current_content or doc.content,
            user_instruction=instruction,
            context_info=context_info,
            chat_history=chat_history
        )

        updated_content = copilot_res.get("updated_content", doc.content)
        change_summary = copilot_res.get("change_summary", "Updated document")
        agent_response = copilot_res.get("agent_response", "I have updated the document with your requested changes.")

        # Calculate visual diff between current document and suggested content
        diff_data = calculate_diff(doc.content, updated_content)
        diff_html = format_diff_html(diff_data.get("diff_text", ""))

        return JSONResponse({
            "success": True,
            "agent_response": agent_response,
            "change_summary": change_summary,
            "updated_content": updated_content,
            "diff_html": diff_html,
            "has_changes": diff_data.get("additions", 0) > 0 or diff_data.get("deletions", 0) > 0,
            "summary": diff_data.get("summary", "")
        })
    except Exception as e:
        print(f"[Copilot Error] {e}")
        return JSONResponse({
            "success": False,
            "error": str(e)
        }, status_code=500)


@app.post("/documents/{doc_id}/copilot-apply")
async def document_copilot_apply(
    doc_id: int,
    data: dict,
    request: Request,
    db: Session = Depends(get_db)
):
    user = require_permission(request, "can_use_copilot")
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    new_content = data.get("updated_content", "").strip()
    change_summary = data.get("change_summary", "Applied AI Copilot modifications").strip()

    if not new_content:
        raise HTTPException(status_code=400, detail="No content provided to apply.")

    new_content = sanitize_markdown_mermaid(new_content)
    diff_data = calculate_diff(doc.content, new_content)

    doc.version += 1
    doc.content = new_content
    db.commit()

    author_name = f"AI Copilot ({user.get('full_name') or user.get('username') or 'Admin'})"
    rev = Revision(
        document_id=doc.id,
        version=doc.version,
        content=new_content,
        author=author_name,
        change_summary=change_summary,
        diff_content=diff_data.get("diff_text", "")
    )
    db.add(rev)
    db.commit()

    return JSONResponse({
        "success": True,
        "version": doc.version,
        "new_version": doc.version,
        "message": f"Successfully committed Version v{doc.version}.0 with AI Copilot changes!"
    })

@app.post("/documents/{doc_id}/request-approval")
async def request_approval_manual(
    doc_id: int,
    request: Request,
    notes: Optional[str] = Form(None),
    db: Session = Depends(get_db)
):
    user = require_permission(request, "can_request_approval")
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    # Determine application and session details
    if doc.session:
        app_name = doc.session.application.name
        session_name = doc.session.name
        sme_email = doc.session.sme_email
        sme_name = doc.session.sme_name
        doc.session.status = "pending_approval"
        redirect_url = f"/sessions/{doc.session_id}"
    elif doc.application:
        app_name = doc.application.name
        session_name = "Enterprise Master System Understanding"
        sme_email = doc.application.sme_default_email or "sme@enterprise.com"
        sme_name = f"{doc.application.name} Lead SME"
        redirect_url = f"/applications/{doc.application_id}?tab=sud"
    else:
        app_name = "Enterprise Application"
        session_name = "Master Document"
        sme_email = "sme@enterprise.com"
        sme_name = "Technical Authority"
        redirect_url = "/"

    token = secrets.token_urlsafe(32)
    approval = ApprovalRequest(
        document_id=doc.id,
        session_id=doc.session_id,
        application_id=doc.application_id or (doc.session.application_id if doc.session else None),
        token=token,
        sme_email=sme_email,
        sme_name=sme_name,
        status="pending",
        requested_by=user.get("full_name") or user.get("username")
    )
    db.add(approval)
    doc.status = "pending_approval"
    db.commit()

    base_url = get_setting("base_url", "http://localhost:8000")
    review_url = f"{base_url}/review/{token}"

    send_result = send_sme_approval_email(
        sme_email=sme_email,
        sme_name=sme_name or "SME",
        app_name=app_name,
        session_name=session_name,
        doc_title=doc.title,
        doc_type=doc.doc_type,
        version=doc.version,
        change_summary=f"Approval requested for Version {doc.version}",
        notes=notes,
        review_url=review_url
    )
    print(f"[SMTP Workflow] Email dispatch status: {send_result}")

    return RedirectResponse(url=redirect_url, status_code=302)

# ================= DOCUMENT EXPORT (DOCX / PDF / MARKDOWN) ================= #

def _resolve_doc_export_meta(doc: Document):
    if doc.session and doc.session.application:
        app_name = doc.session.application.name
        scope_name = doc.session.name
    elif doc.application:
        app_name = doc.application.name
        scope_name = "Workspace_TUD"
    else:
        app_name = "Workspace"
        scope_name = "Document"
    doc_label = "TUD" if doc.doc_type == "SUD" else doc.doc_type
    raw_filename = f"{app_name}_{scope_name}_{doc_label}_v{doc.version}"
    safe_name = re.sub(r'[^a-zA-Z0-9_\-]', '_', raw_filename)
    return app_name, scope_name, doc_label, safe_name

@app.get("/documents/{doc_id}/export/docx")
async def export_document_docx(doc_id: int, request: Request, db: Session = Depends(get_db)):
    require_auth(request)
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    app_name, scope_name, doc_label, safe_name = _resolve_doc_export_meta(doc)

    docx_io = markdown_to_docx(
        title=doc.title or f"{doc_label} - {scope_name}",
        content_md=doc.content or "",
        app_name=app_name,
        doc_type=doc_label,
        version=doc.version
    )

    return Response(
        content=docx_io.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}.docx"'
        }
    )

@app.get("/documents/{doc_id}/export/pdf")
async def export_document_pdf(doc_id: int, request: Request, db: Session = Depends(get_db)):
    require_auth(request)
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    app_name, scope_name, doc_label, safe_name = _resolve_doc_export_meta(doc)

    pdf_io = markdown_to_pdf(
        title=doc.title or f"{doc_label} - {scope_name}",
        content_md=doc.content or "",
        app_name=app_name,
        doc_type=doc_label,
        version=doc.version
    )

    return Response(
        content=pdf_io.getvalue(),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}.pdf"'
        }
    )

@app.get("/documents/{doc_id}/export/md")
async def export_document_markdown(doc_id: int, request: Request, db: Session = Depends(get_db)):
    require_auth(request)
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    _, _, _, safe_name = _resolve_doc_export_meta(doc)

    return Response(
        content=doc.content or "",
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}.md"'
        }
    )

# ================= SME REVIEW PORTAL (NO AUTH REQUIRED FOR SME) ================= #

@app.get("/review/{token}", response_class=HTMLResponse)
async def sme_review_page(token: str, request: Request, db: Session = Depends(get_db)):
    approval = db.query(ApprovalRequest).filter(ApprovalRequest.token == token).first()
    if not approval:
        raise HTTPException(status_code=404, detail="Invalid or expired review link")

    doc = approval.document
    sess = approval.session
    app_obj = doc.application or (sess.application if sess else None)
    latest_rev = doc.revisions[0] if doc.revisions else None

    diff_html = format_diff_html(latest_rev.diff_content if latest_rev else "")

    return templates.TemplateResponse("sme_review.html", {
        "request": request,
        "user": get_current_user(request), # optional
        "approval_request": approval,
        "document": doc,
        "session": sess,
        "application": app_obj,
        "latest_revision": latest_rev,
        "formatted_diff": diff_html
    })

@app.post("/review/{token}/submit")
async def sme_review_submit(
    token: str,
    decision: str = Form(...), # 'approved' or 'changes_requested'
    comments: Optional[str] = Form(None),
    db: Session = Depends(get_db)
):
    approval = db.query(ApprovalRequest).filter(ApprovalRequest.token == token).first()
    if not approval:
        raise HTTPException(status_code=404, detail="Invalid or expired review token")

    approval.status = decision
    approval.comments = comments.strip() if comments else None
    approval.responded_at = datetime.datetime.utcnow()

    doc = approval.document
    doc.status = decision
    if doc.session:
        doc.session.status = decision

    db.commit()

    # Send status notification email to system admin
    admin_user = db.query(User).filter(User.role == "admin").first()
    admin_email = admin_user.email if admin_user and admin_user.email else None
    if admin_email:
        app_name = doc.application.name if doc.application else (doc.session.application.name if doc.session else "Application")
        session_name = doc.session.name if doc.session else "Enterprise Master System Understanding"
        send_approval_status_notification(
            to_email=admin_email,
            app_name=app_name,
            session_name=session_name,
            doc_type=doc.doc_type,
            status=decision,
            sme_name=approval.sme_name or approval.sme_email,
            comments=comments
        )

    return RedirectResponse(url=f"/review/{token}", status_code=302)

# ================= SETTINGS, USERS & TESTS ================= #

@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, db: Session = Depends(get_db)):
    user = require_permission(request, "can_manage_settings")
    all_settings = get_all_settings()
    users = db.query(User).order_by(User.created_at.asc()).all()
    return templates.TemplateResponse("settings.html", {
        "request": request,
        "user": user,
        "perms": get_user_permissions(user),
        "settings": all_settings,
        "users": users,
        "valid_roles": VALID_ROLES
    })

@app.post("/settings/users/create")
async def create_user_account(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    full_name: str = Form(...),
    email: Optional[str] = Form(None),
    role: str = Form("readonly"),
    db: Session = Depends(get_db)
):
    require_permission(request, "can_manage_users")
    uname = username.strip()
    target_role = role.strip().lower()
    if target_role not in VALID_ROLES:
        target_role = "readonly"
    existing = db.query(User).filter(User.username == uname).first()
    if existing:
        existing.full_name = full_name.strip() or existing.full_name
        existing.email = email.strip() if email else existing.email
        existing.role = target_role
        if password.strip():
            existing.password_hash = hash_password(password.strip())
    else:
        db.add(User(
            username=uname,
            password_hash=hash_password(password.strip() or "welcome123"),
            full_name=full_name.strip() or uname,
            email=email.strip() if email else None,
            role=target_role
        ))
    db.commit()
    return RedirectResponse(url="/settings", status_code=302)

@app.post("/settings/users/{user_id}/role")
async def update_user_role(
    user_id: int,
    request: Request,
    role: str = Form(...),
    db: Session = Depends(get_db)
):
    require_permission(request, "can_manage_users")
    target = db.query(User).filter(User.id == user_id).first()
    if target and role.strip().lower() in VALID_ROLES:
        target.role = role.strip().lower()
        db.commit()
    return RedirectResponse(url="/settings", status_code=302)

@app.post("/settings/users/{user_id}/delete")
async def delete_user_account(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    current = require_permission(request, "can_manage_users")
    target = db.query(User).filter(User.id == user_id).first()
    if target and target.id != current.get("id") and target.username != "admin":
        db.delete(target)
        db.commit()
    return RedirectResponse(url="/settings", status_code=302)

@app.post("/settings/save")
async def save_settings(
    request: Request,
    gemini_api_key: Optional[str] = Form(None),
    gemini_model: str = Form("gemini-2.0-flash"),
    gemini_fallback_model: str = Form("gemini-2.0-flash-lite"),
    smtp_host: str = Form("smtp.gmail.com"),
    smtp_port: str = Form("587"),
    smtp_user: Optional[str] = Form(None),
    smtp_password: Optional[str] = Form(None),
    smtp_from_email: Optional[str] = Form(None),
    smtp_from_name: str = Form("LTSS Knowledge Management"),
    smtp_use_tls: Optional[str] = Form("false"),
    base_url: str = Form("http://localhost:8000")
):
    require_permission(request, "can_manage_settings")
    
    # Save settings only if not masked or provided
    if gemini_api_key and not gemini_api_key.startswith("••••") and not "••••••••" in gemini_api_key:
        set_setting("gemini_api_key", gemini_api_key.strip(), is_secret=True)

    set_setting("gemini_model", gemini_model.strip())
    set_setting("gemini_fallback_model", gemini_fallback_model.strip())
    set_setting("smtp_host", smtp_host.strip())
    set_setting("smtp_port", smtp_port.strip())

    if smtp_user is not None:
        set_setting("smtp_user", smtp_user.strip())

    if smtp_password and not smtp_password.startswith("••••") and not "••••••••" in smtp_password:
        set_setting("smtp_password", smtp_password.strip(), is_secret=True)

    set_setting("smtp_from_email", smtp_from_email.strip() if smtp_from_email else "")
    set_setting("smtp_from_name", smtp_from_name.strip() if smtp_from_name else "LTSS Knowledge Management")
    set_setting("smtp_use_tls", "true" if smtp_use_tls == "true" else "false")
    set_setting("base_url", base_url.strip() or "http://localhost:8000")

    return RedirectResponse(url="/settings", status_code=302)

@app.post("/settings/test-gemini")
async def api_test_gemini(data: dict, request: Request):
    require_permission(request, "can_manage_settings")
    key = data.get("api_key", "")
    model = data.get("model", "")
    if not key or "••••" in key:
        key = get_setting("gemini_api_key")
    result = test_gemini_connection(key, model)
    return JSONResponse(content=result)

@app.post("/settings/test-smtp")
async def api_test_smtp(data: dict, request: Request):
    require_permission(request, "can_manage_settings")
    to_email = data.get("to_email", "")
    host = get_setting("smtp_host", "smtp.gmail.com")
    port = int(get_setting("smtp_port", "587") or "587")
    user = get_setting("smtp_user", "")
    password = get_setting("smtp_password", "")
    use_tls = get_setting("smtp_use_tls", "true") == "true"

    result = test_smtp_connection(host, port, user, password, use_tls, to_email)
    return JSONResponse(content=result)

# Media streaming route for videos
@app.get("/media/video/{session_id}")
async def stream_session_video(session_id: int, db: Session = Depends(get_db)):
    sess = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not sess or not sess.file_path or not os.path.exists(sess.file_path):
        raise HTTPException(status_code=404, detail="Video file not found")
    return FileResponse(sess.file_path, media_type="video/mp4")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
