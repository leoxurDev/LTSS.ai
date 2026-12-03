"""Django views for LTSS.ai (Minimal Glass Multi-Display Architecture)."""

import datetime
import io
import json
import os
import re
import tempfile
import threading
import uuid
from urllib.parse import quote

from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.core.files.uploadedfile import UploadedFile
from django.db.models import Sum
from django.http import (
    FileResponse,
    Http404,
    HttpResponse,
    HttpResponseForbidden,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from app.config import DEFAULT_SETTINGS, get_all_settings, get_setting, set_setting
from app.services.diff_service import calculate_diff, format_diff_html
from app.services.export_service import markdown_to_docx, markdown_to_pdf
from app.services.gemini_service import (
    RECOMMENDED_MODELS,
    copilot_agent_edit,
    enrich_standard_operating_procedure,
    extract_relevant_topics_from_sessions,
    generate_application_system_understanding_document,
    generate_standard_operating_procedure,
    generate_workspace_assessment,
    get_sample_demo_data,
    list_available_gemini_models,
    refine_transcript_document,
    test_gemini_connection,
    workspace_copilot_qa,
)
from app.services.ingestion_service import (
    download_from_google_drive,
    download_video_url,
    extract_gdrive_id,
    format_seconds,
)
from app.services.mermaid_service import sanitize_markdown_mermaid
from app.services.smtp_service import send_sme_approval_email, test_smtp_connection
from core.models import (
    ROLE_CHOICES,
    ApprovalRequest,
    Assessment,
    AssessmentAttempt,
    CompressedMedia,
    Document,
    Revision,
    Session,
    TranscriptSegment,
    UserProfile,
    Workspace,
    WorkspaceChatMessage,
    WorkspaceChatThread,
)
from core.permissions import ROLE_LABELS, get_user_permissions, require_permission
from core.services.media_compression import (
    compress_and_store_video,
    decompress_media_bytes,
)
from core.services.pipeline import (
    PROCESSING_PROGRESS,
    execute_ai_pipeline,
    set_processing_progress,
)

User = get_user_model()


# ==================== AUTHENTICATION & FIRST-RUN SUPERUSER SETUP ==================== #


def login_view(request):
    if request.user.is_authenticated:
        return redirect("/")

    has_superuser = User.objects.filter(is_superuser=True).exists()
    error = None
    next_url = request.GET.get("next") or request.POST.get("next") or "/"

    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""
        user = authenticate(request, username=username, password=password)
        if user is not None and user.is_active:
            login(request, user)
            return redirect(next_url if next_url.startswith("/") else "/")
        error = "Invalid username or password. Please verify your credentials."

    return render(
        request,
        "core/login.html",
        {"error": error, "has_superuser": has_superuser, "next": next_url},
    )


def setup_superuser_view(request):
    """One-time superuser onboarding view — disabled permanently once a superuser exists."""
    if User.objects.filter(is_superuser=True).exists():
        return redirect("/login/")

    error = None
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        email = (request.POST.get("email") or "").strip()
        full_name = (request.POST.get("full_name") or "").strip()
        password = request.POST.get("password") or ""
        confirm = request.POST.get("confirm_password") or ""

        if len(username) < 3:
            error = "Username must be at least 3 characters."
        elif len(password) < 6:
            error = "Password must be at least 6 characters."
        elif password != confirm:
            error = "Passwords do not match."
        elif User.objects.filter(username=username).exists():
            error = f"Username '{username}' already exists."
        else:
            su = User.objects.create_superuser(
                username=username,
                email=email,
                password=password,
                first_name=full_name or username,
            )
            UserProfile.objects.update_or_create(
                user=su, defaults={"role": "admin", "job_title": "Superuser Administrator"}
            )
            login(request, su)
            return redirect("/")

    return render(request, "core/setup_superuser.html", {"error": error})


def logout_view(request):
    logout(request)
    return redirect("/login/")


# ==================== HOME PAGE & WORKSPACES ==================== #


@login_required
def dashboard(request):
    workspaces = Workspace.objects.all().prefetch_related("sessions", "documents")
    total_sessions = Session.objects.count()
    total_docs = Document.objects.count()
    pending_approvals = ApprovalRequest.objects.filter(status="pending").count()

    storage_agg = CompressedMedia.objects.aggregate(
        orig=Sum("original_size_bytes"),
        comp=Sum("compressed_size_bytes"),
    )
    orig_bytes = storage_agg.get("orig") or 0
    comp_bytes = storage_agg.get("comp") or 0
    saved_pct = (
        round(((orig_bytes - comp_bytes) / orig_bytes) * 100.0, 1)
        if orig_bytes > 0 and orig_bytes >= comp_bytes
        else 0.0
    )

    return render(
        request,
        "core/dashboard.html",
        {
            "workspaces": workspaces,
            "stats": {
                "workspaces": workspaces.count(),
                "sessions": total_sessions,
                "documents": total_docs,
                "pending_approvals": pending_approvals,
                "orig_mb": round(orig_bytes / (1024 * 1024), 2),
                "comp_mb": round(comp_bytes / (1024 * 1024), 2),
                "saved_pct": saved_pct,
            },
        },
    )


@require_POST
@require_permission("can_create_workspace")
def create_workspace(request):
    name = (request.POST.get("name") or "").strip()
    if not name:
        return redirect("/")
    ws = Workspace.objects.create(
        name=name,
        domain=(request.POST.get("domain") or "General Enterprise").strip(),
        sme_default_email=(request.POST.get("sme_default_email") or "").strip(),
        description=(request.POST.get("description") or "").strip(),
        created_by=request.user,
    )
    return redirect(f"/workspaces/{ws.id}/")


@login_required
def workspace_detail(request, workspace_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    sessions = workspace.sessions.prefetch_related("documents", "media_assets").all()
    tud_doc = (
        workspace.documents.filter(doc_type__in=["TUD", "SUD"], session__isnull=True)
        .order_by("-version", "-id")
        .first()
    )
    revisions = tud_doc.revisions.all() if tud_doc else []
    latest_approval = (
        ApprovalRequest.objects.filter(document=tud_doc).first() if tud_doc else None
    )

    transcribed_sessions = [
        s
        for s in sessions
        if s.transcript_segments.exists()
        or s.documents.filter(doc_type="TRANSCRIPT").exists()
    ]

    storage_agg = CompressedMedia.objects.filter(session__workspace=workspace).aggregate(
        orig=Sum("original_size_bytes"),
        comp=Sum("compressed_size_bytes"),
    )
    orig_b = storage_agg.get("orig") or 0
    comp_b = storage_agg.get("comp") or 0
    ws_saved_pct = (
        round(((orig_b - comp_b) / orig_b) * 100.0, 1)
        if orig_b > 0 and orig_b >= comp_b
        else 0.0
    )

    assessments = workspace.assessments.all()
    user_attempts = {}
    for att in AssessmentAttempt.objects.filter(
        assessment__workspace=workspace, user=request.user
    ).order_by("-submitted_at"):
        if att.assessment_id not in user_attempts:
            user_attempts[att.assessment_id] = att

    assessment_rows = [
        {"assessment": a, "latest_attempt": user_attempts.get(a.id)}
        for a in assessments
    ]

    chat_threads = [
        {
            "id": th.id,
            "title": th.title,
            "message_count": th.messages.count(),
            "updated_at": th.updated_at.strftime("%b %d, %H:%M"),
        }
        for th in workspace.chat_threads.filter(user=request.user).prefetch_related("messages").order_by("-updated_at", "-id")[:30]
    ]

    return render(
        request,
        "core/workspace_detail.html",
        {
            "workspace": workspace,
            "sessions": sessions,
            "transcribed_sessions": transcribed_sessions,
            "tud_doc": tud_doc,
            "revisions": revisions,
            "latest_approval": latest_approval,
            "assessment_rows": assessment_rows,
            "chat_threads": chat_threads,
            "ws_storage": {
                "orig_mb": round(orig_b / (1024 * 1024), 2),
                "comp_mb": round(comp_b / (1024 * 1024), 2),
                "saved_pct": ws_saved_pct,
            },
        },
    )


@require_POST
@require_permission("can_create_workspace")
def delete_workspace(request, workspace_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    workspace.delete()
    return redirect("/")


# ==================== TUD TOPIC FILTERING & GENERATION ==================== #


def _get_best_session_transcript_text(session: Session) -> str:
    """Return the most complete transcript text (preferring refined/edited Master Transcript when richer)."""
    segs = list(session.transcript_segments.all())
    segs_txt = (
        "\n".join(f"[{seg.timestamp_formatted}] {seg.speaker}: {seg.text}" for seg in segs)
        if segs
        else ""
    )
    td = session.documents.filter(doc_type="TRANSCRIPT").first()
    td_txt = td.content if td and td.content else ""
    if td_txt.strip() and (len(segs) < 3 or len(td_txt.strip()) >= len(segs_txt.strip())):
        return td_txt
    return segs_txt or td_txt


def _collect_sessions_payload(workspace: Workspace, session_ids=None):
    qs = workspace.sessions.prefetch_related("transcript_segments", "documents").order_by("id")
    if session_ids:
        qs = qs.filter(id__in=session_ids)

    payload = []
    for s in qs:
        txt = _get_best_session_transcript_text(s)
        if not txt.strip():
            sd = s.documents.filter(doc_type="SOP").first()
            txt = sd.content if sd and sd.content else ""
        if txt.strip():
            payload.append(
                {
                    "id": s.id,
                    "name": s.name,
                    "transcript": txt,
                    "transcript_content": txt,
                }
            )
    return payload


@require_POST
@require_permission("can_generate_tud", json_error=True)
def extract_workspace_topics(request, workspace_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        body = {}
    session_ids = body.get("session_ids") or None
    if isinstance(session_ids, list):
        session_ids = [int(x) for x in session_ids if str(x).isdigit()]

    sessions_data = _collect_sessions_payload(workspace, session_ids)
    if not sessions_data:
        return JsonResponse(
            {
                "success": False,
                "error": "No generated transcripts found in the selected sessions.",
            },
            status=400,
        )

    topics = extract_relevant_topics_from_sessions(workspace.name, sessions_data)
    return JsonResponse({"success": True, "topics": topics})


@require_POST
@require_permission("can_generate_tud")
def generate_workspace_tud(request, workspace_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    selected_ids_raw = request.POST.getlist("session_ids")
    session_ids = [int(x) for x in selected_ids_raw if str(x).isdigit()]
    include_sops = (request.POST.get("include_sops") or "true").lower() in ("1", "true", "yes")
    selected_topics = [t.strip() for t in request.POST.getlist("selected_topics") if t.strip()]
    focus_topics = (request.POST.get("focus_topics") or "").strip()

    combined_parts = []
    if selected_topics:
        combined_parts.append("ONLY COVER THESE RELEVANT TOPICS: " + "; ".join(selected_topics))
    if focus_topics:
        combined_parts.append(focus_topics)
    final_focus = " | ".join(combined_parts) or None

    qs = workspace.sessions.prefetch_related("transcript_segments", "documents", "media_assets").order_by("id")
    if session_ids:
        qs = qs.filter(id__in=session_ids)

    sessions_data = []
    for s in qs:
        segs = list(s.transcript_segments.all())
        txt = _get_best_session_transcript_text(s)
        sop_doc = s.documents.filter(doc_type="SOP").first() if include_sops else None

        s_imgs = []
        for seg in segs:
            if seg.image_path:
                s_imgs.append(
                    {
                        "image_path": seg.image_path,
                        "timestamp_formatted": seg.timestamp_formatted,
                        "visual_summary": f"Session '{s.name}' frame at {seg.timestamp_formatted}",
                    }
                )
        if not s_imgs:
            all_frames = list(s.media_assets.filter(asset_kind="frame"))
            if len(all_frames) > 16:
                step = len(all_frames) / 16.0
                all_frames = [all_frames[int(i * step)] for i in range(16)]
            for fm in all_frames:
                s_imgs.append(
                    {
                        "image_path": f"/media/db/{fm.id}/",
                        "timestamp_formatted": format_seconds(fm.timestamp_seconds or 0),
                        "visual_summary": f"Session '{s.name}' keyframe",
                    }
                )

        if txt.strip() or (sop_doc and sop_doc.content.strip()):
            sessions_data.append(
                {
                    "name": s.name,
                    "sme_name": s.sme_name or "SME",
                    "transcript_content": txt,
                    "sop_content": sop_doc.content if sop_doc else "",
                    "visual_screenshots": s_imgs,
                }
            )

    if not sessions_data:
        return redirect(f"/workspaces/{workspace.id}/?tab=tud&error=no_transcripts")

    try:
        raw_md = generate_application_system_understanding_document(
            app_name=workspace.name,
            app_description=workspace.description or workspace.domain,
            selected_sessions=sessions_data,
            focus_topics=final_focus,
            sme_lead=request.user.username,
        )
    except Exception as exc:
        return redirect(f"/workspaces/{workspace.id}/?tab=tud&error={quote(str(exc)[:260])}")
    tud_md = sanitize_markdown_mermaid(raw_md)

    existing = workspace.documents.filter(doc_type__in=["TUD", "SUD"], session__isnull=True).first()
    if not existing:
        doc = Document.objects.create(
            workspace=workspace,
            session=None,
            doc_type="TUD",
            title=f"Technical Understanding Document (TUD): {workspace.name}",
            content=tud_md,
            version=1,
            status="draft",
        )
        Revision.objects.create(
            document=doc,
            version=1,
            content=tud_md,
            author=request.user.username,
            change_summary="Initial Workspace Technical Understanding Document synthesized from filtered topics.",
        )
    else:
        old = existing.content
        diff_res = calculate_diff(old, tud_md)
        existing.doc_type = "TUD"
        existing.title = f"Technical Understanding Document (TUD): {workspace.name}"
        existing.content = tud_md
        existing.version += 1
        existing.save()
        Revision.objects.create(
            document=existing,
            version=existing.version,
            content=tud_md,
            author=request.user.username,
            change_summary="Regenerated TUD from selected relevant session topics.",
            diff_content=diff_res["diff_text"],
        )

    return redirect(f"/workspaces/{workspace.id}/?tab=tud")


# ==================== SESSIONS & DB-COMPRESSED MEDIA UPLOAD ==================== #


def _background_ingest_worker(
    session_id: int,
    source_type: str,
    source_url: str,
    tmp_path: str = "",
    filename: str = "",
    mime_type: str = "",
):
    """Downloads (if remote) and compresses media into SQLite asynchronously with live progress."""
    try:
        sess = Session.objects.filter(id=session_id).first()
        if not sess:
            return

        if source_type == "manual_upload" and tmp_path:
            set_processing_progress(
                session_id,
                1,
                "Compressing Video into DB",
                f"Compressing {filename} via FFmpeg H.264 / zlib into database...",
                45,
            )
            compress_and_store_video(
                sess, tmp_path, filename, mime_type=mime_type, delete_source=True
            )
        elif source_type == "gdrive" and source_url:
            file_id = extract_gdrive_id(source_url)
            if not file_id:
                raise ValueError("Could not parse Google Drive file ID from URL.")
            set_processing_progress(
                session_id, 1, "Google Drive Download", "Downloading shared Google Drive video...", 25
            )
            fd, dl_path = tempfile.mkstemp(suffix=".mp4", prefix=f"ltss_gd_{session_id}_")
            os.close(fd)
            ok = download_from_google_drive(file_id, dl_path)
            if not ok:
                if os.path.exists(dl_path):
                    os.remove(dl_path)
                raise ValueError("Google Drive download failed or link is restricted.")
            if not Session.objects.filter(id=session_id).exists():
                if os.path.exists(dl_path):
                    os.remove(dl_path)
                return
            set_processing_progress(
                session_id, 2, "Compressing Video into DB", "FFmpeg H.264 compressing video into DB...", 65
            )
            compress_and_store_video(
                sess, dl_path, f"session_{session_id}_gdrive.mp4", delete_source=True
            )
        elif source_type in ("url", "sharepoint") and source_url:
            set_processing_progress(
                session_id,
                1,
                "Downloading Video URL",
                "Fetching remote video stream...",
                20,
            )
            saved_path, file_name, dur_sec = download_video_url(source_url, session_id)
            if not Session.objects.filter(id=session_id).exists():
                if saved_path and os.path.exists(saved_path):
                    os.remove(saved_path)
                return
            if dur_sec > 0:
                Session.objects.filter(id=session_id).update(duration=format_seconds(dur_sec))
                sess.duration = format_seconds(dur_sec)
            set_processing_progress(
                session_id,
                2,
                "Compressing Video into DB",
                f"Transcoding {file_name} with FFmpeg H.264 into compressed DB storage...",
                65,
            )
            compress_and_store_video(sess, saved_path, file_name, delete_source=True)

        if Session.objects.filter(id=session_id).exists():
            set_processing_progress(
                session_id,
                4,
                "Compressed in DB",
                "Video compressed and stored safely in database.",
                100,
            )
    except Exception as exc:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        if Session.objects.filter(id=session_id).exists():
            Session.objects.filter(id=session_id).update(
                status="error", error_message=str(exc)
            )
            set_processing_progress(
                session_id, 1, "Media Ingestion Failed", str(exc), 0, error=str(exc)
            )


def _ingest_media_into_session(
    sess: Session,
    source_type: str,
    source_url: str,
    uploaded_file: UploadedFile = None,
):
    """Stores video compressed in DB (synchronously for small uploads <=5MB, async for large/URLs)."""
    cleaned_url = source_url.strip() if source_url else ""
    Session.objects.filter(id=sess.id).update(
        source_type=source_type,
        source_url=cleaned_url,
        error_message="",
    )
    sess.source_type = source_type
    sess.source_url = cleaned_url
    sess.error_message = ""

    if source_type == "manual_upload" and uploaded_file:
        ext = os.path.splitext(uploaded_file.name)[1] or ".mp4"
        fd, tmp_path = tempfile.mkstemp(suffix=ext, prefix=f"ltss_up_{sess.id}_")
        os.close(fd)
        with open(tmp_path, "wb") as f:
            for chunk in uploaded_file.chunks():
                f.write(chunk)

        if os.path.getsize(tmp_path) <= 5 * 1024 * 1024:
            compress_and_store_video(
                sess,
                tmp_path,
                uploaded_file.name,
                mime_type=uploaded_file.content_type,
                delete_source=True,
            )
        else:
            Session.objects.filter(id=sess.id).update(status="uploading")
            set_processing_progress(
                sess.id, 1, "Queued for Compression", f"Compressing {uploaded_file.name}...", 15
            )
            threading.Thread(
                target=_background_ingest_worker,
                args=(
                    sess.id,
                    source_type,
                    cleaned_url,
                    tmp_path,
                    uploaded_file.name,
                    uploaded_file.content_type or "video/mp4",
                ),
                daemon=True,
            ).start()
    elif source_type in ("gdrive", "url", "sharepoint") and cleaned_url:
        Session.objects.filter(id=sess.id).update(status="uploading")
        set_processing_progress(
            sess.id,
            1,
            "Downloading & Compressing",
            f"Starting remote download from {source_type}...",
            10,
        )
        threading.Thread(
            target=_background_ingest_worker,
            args=(sess.id, source_type, cleaned_url),
            daemon=True,
        ).start()


@require_POST
@require_permission("can_create_session")
def create_session(request, workspace_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    name = (request.POST.get("name") or "").strip() or f"Session {workspace.sessions.count() + 1}"
    source_type = request.POST.get("source_type") or "manual_upload"
    source_url = request.POST.get("source_url") or ""
    media_file = request.FILES.get("media_file")

    sess = Session.objects.create(
        workspace=workspace,
        name=name,
        sme_name=(request.POST.get("sme_name") or "SME").strip(),
        sme_email=(request.POST.get("sme_email") or workspace.sme_default_email or "").strip(),
        source_type=source_type,
        source_url=source_url,
        status="draft",
    )

    try:
        _ingest_media_into_session(sess, source_type, source_url, media_file)
    except Exception as exc:
        sess.status = "error"
        sess.error_message = str(exc)
        sess.save(update_fields=["status", "error_message"])

    return redirect(f"/sessions/{sess.id}/")


@require_POST
@require_permission("can_create_session")
def create_demo_session(request, workspace_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    sess = Session.objects.create(
        workspace=workspace,
        name=f"Session {workspace.sessions.count() + 1}: Architecture Walkthrough",
        duration="25 mins",
        sme_name="Lead Architect",
        sme_email=workspace.sme_default_email or "",
        source_type="url",
        status="transcribed",
    )
    sample = get_sample_demo_data(workspace.name, sess.name, sess.sme_name)
    demo_segs = sample.get("transcript_segments", [])
    for idx, seg in enumerate(demo_segs):
        TranscriptSegment.objects.create(
            session=sess,
            timestamp_seconds=float(seg.get("timestamp_seconds", 0.0)),
            timestamp_formatted=seg.get("timestamp_formatted", "00:00"),
            speaker=seg.get("speaker", sess.sme_name),
            text=seg.get("text", ""),
            order_idx=idx,
        )
    trans_lines = [
        f"# Master Video Transcript: {sess.name}\n",
        f"**Workspace:** {workspace.name}  ",
        f"**Session:** {sess.name}  \n---\n",
    ]
    for seg in demo_segs:
        trans_lines.append(f"**{seg['speaker']}** ({seg['timestamp_formatted']}): {seg['text']}\n")

    t_doc = Document.objects.create(
        workspace=workspace,
        session=sess,
        doc_type="TRANSCRIPT",
        title=f"Master Transcript: {sess.name}",
        content="\n".join(trans_lines),
        version=1,
    )
    sop_md = sanitize_markdown_mermaid(sample.get("sop_content", ""))
    s_doc = Document.objects.create(
        workspace=workspace,
        session=sess,
        doc_type="SOP",
        title=f"Standard Operating Procedure: {sess.name}",
        content=sop_md,
        version=1,
    )
    Revision.objects.create(
        document=s_doc,
        version=1,
        content=sop_md,
        author=request.user.username,
        change_summary="Sample Technical SOP generated",
    )
    return redirect(f"/sessions/{sess.id}/")


@login_required
def session_detail(request, session_id: int):
    sess = get_object_or_404(Session.objects.select_related("workspace"), id=session_id)
    transcript_doc = sess.documents.filter(doc_type="TRANSCRIPT").first()
    sop_doc = sess.documents.filter(doc_type="SOP").first()
    segments = sess.transcript_segments.all()
    frames = sess.media_assets.filter(asset_kind="frame")
    primary_media = sess.primary_media

    if not transcript_doc and segments.exists():
        lines = [
            f"# Master Video Transcript: {sess.name}\n",
            f"**Workspace:** {sess.workspace.name}  ",
            f"**Duration:** {sess.duration}  \n---\n",
        ]
        for seg in segments:
            if seg.image_path:
                lines.append(f"![Frame {seg.timestamp_formatted}]({seg.image_path})\n")
            lines.append(f"### [{seg.timestamp_formatted}] {seg.speaker}\n{seg.text}\n")
        transcript_doc = Document.objects.create(
            workspace=sess.workspace,
            session=sess,
            doc_type="TRANSCRIPT",
            title=f"Master Transcript: {sess.name}",
            content="\n".join(lines),
            version=1,
        )

    doc_ids = [d.id for d in (transcript_doc, sop_doc) if d is not None]
    revisions = Revision.objects.filter(document_id__in=doc_ids).order_by("-created_at", "-version")
    latest_approval = ApprovalRequest.objects.filter(session=sess).first()

    return render(
        request,
        "core/session_detail.html",
        {
            "session": sess,
            "workspace": sess.workspace,
            "transcript_doc": transcript_doc,
            "sop_doc": sop_doc,
            "segments": segments,
            "frames": frames,
            "primary_media": primary_media,
            "revisions": revisions,
            "latest_approval": latest_approval,
        },
    )


@require_POST
@require_permission("can_upload_video")
def upload_session_media(request, session_id: int):
    sess = get_object_or_404(Session, id=session_id)
    source_type = request.POST.get("source_type") or "manual_upload"
    source_url = request.POST.get("source_url") or ""
    media_file = request.FILES.get("media_file")

    try:
        _ingest_media_into_session(sess, source_type, source_url, media_file)
    except Exception as exc:
        sess.error_message = str(exc)
        sess.save(update_fields=["error_message"])
    return redirect(f"/sessions/{sess.id}/")


@require_POST
@require_permission("can_process_ai", json_error=True)
def process_session_ai(request, session_id: int):
    sess = get_object_or_404(Session, id=session_id)
    sess.status = "processing"
    sess.error_message = ""
    sess.save(update_fields=["status", "error_message", "updated_at"])

    set_processing_progress(
        session_id, 1, "Queued", "Starting compressed media extraction & Gemini AI pipeline...", 2
    )
    t = threading.Thread(target=execute_ai_pipeline, args=(session_id,), daemon=True)
    t.start()
    return JsonResponse({"success": True, "session_id": session_id})


@login_required
def session_progress(request, session_id: int):
    sess = get_object_or_404(Session, id=session_id)
    prog = PROCESSING_PROGRESS.get(session_id)
    if not prog:
        if sess.status == "error":
            prog = {
                "status": "error",
                "stage": 1,
                "stage_name": "Error",
                "details": sess.error_message,
                "percent": 0,
                "error": sess.error_message,
            }
        elif sess.status in ("uploaded", "transcribed", "completed", "approved"):
            prog = {
                "status": "completed",
                "stage": 4,
                "stage_name": "Complete",
                "details": "Ready",
                "percent": 100,
                "error": None,
            }
        elif sess.status == "uploading":
            prog = {
                "status": "processing",
                "stage": 1,
                "stage_name": "Ingesting & Compressing Media",
                "details": "Downloading & compressing video into DB...",
                "percent": 25,
                "error": None,
            }
        else:
            prog = {
                "status": "idle",
                "stage": 0,
                "stage_name": "Idle",
                "details": "Waiting to start",
                "percent": 0,
                "error": None,
            }
    return JsonResponse(prog)


@require_POST
@require_permission("can_generate_sop")
def generate_session_sop(request, session_id: int):
    sess = get_object_or_404(Session.objects.select_related("workspace"), id=session_id)
    segs = list(sess.transcript_segments.all())
    trans_doc = sess.documents.filter(doc_type="TRANSCRIPT").first()

    if segs:
        transcript_text = "\n".join(
            f"[{seg.timestamp_formatted}] {seg.speaker}: {seg.text}" for seg in segs
        )
    elif trans_doc and trans_doc.content.strip():
        transcript_text = trans_doc.content
    else:
        return redirect(f"/sessions/{sess.id}/?tab=transcript&error=no_transcript")

    visual_frames = []
    for seg in segs:
        if seg.image_path:
            visual_frames.append(
                {
                    "image_path": seg.image_path,
                    "timestamp_formatted": seg.timestamp_formatted,
                    "visual_summary": "Key screen state",
                }
            )
    if not visual_frames:
        for fm in sess.media_assets.filter(asset_kind="frame")[:12]:
            visual_frames.append(
                {
                    "image_path": f"/media/db/{fm.id}/",
                    "timestamp_formatted": format_seconds(fm.timestamp_seconds or 0),
                    "visual_summary": "Captured video frame",
                }
            )

    try:
        raw_sop = generate_standard_operating_procedure(
            transcript_text=transcript_text,
            app_name=sess.workspace.name,
            session_name=sess.name,
            sme_name=sess.sme_name or "SME",
            visual_frames=visual_frames,
        )
    except Exception as exc:
        sess.error_message = f"AI SOP generation temporarily unavailable across fallback models (check model selection in Settings): {str(exc)[:260]}"
        sess.save(update_fields=["error_message", "updated_at"])
        return redirect(f"/sessions/{sess.id}/?tab=sop")
    sop_md = sanitize_markdown_mermaid(raw_sop)

    sop_doc = sess.documents.filter(doc_type="SOP").first()
    if not sop_doc:
        sop_doc = Document.objects.create(
            workspace=sess.workspace,
            session=sess,
            doc_type="SOP",
            title=f"Technical SOP: {sess.name}",
            content=sop_md,
            version=1,
            status="draft",
        )
        Revision.objects.create(
            document=sop_doc,
            version=1,
            content=sop_md,
            author=request.user.username,
            change_summary="Generated technical SOP from session transcript.",
        )
    else:
        diff_res = calculate_diff(sop_doc.content, sop_md)
        sop_doc.content = sop_md
        sop_doc.version += 1
        sop_doc.save()
        Revision.objects.create(
            document=sop_doc,
            version=sop_doc.version,
            content=sop_md,
            author=request.user.username,
            change_summary="Regenerated technical SOP from transcript.",
            diff_content=diff_res["diff_text"],
        )

    return redirect(f"/sessions/{sess.id}/?tab=sop")


@require_POST
@require_permission("can_generate_sop")
def enrich_session_sop(request, session_id: int):
    sess = get_object_or_404(Session.objects.select_related("workspace"), id=session_id)
    sop_doc = sess.documents.filter(doc_type="SOP").first()
    if not sop_doc:
        return generate_session_sop(request, session_id)

    segs = list(sess.transcript_segments.all())
    trans_doc = sess.documents.filter(doc_type="TRANSCRIPT").first()
    if segs:
        transcript_text = "\n".join(
            f"[{seg.timestamp_formatted}] {seg.speaker}: {seg.text}" for seg in segs
        )
    elif trans_doc:
        transcript_text = trans_doc.content
    else:
        transcript_text = ""

    visual_frames = []
    for fm in sess.media_assets.filter(asset_kind="frame")[:16]:
        visual_frames.append(
            {
                "image_path": f"/media/db/{fm.id}/",
                "timestamp_formatted": format_seconds(fm.timestamp_seconds or 0),
                "visual_summary": "Captured video frame",
            }
        )

    try:
        enriched_md = sanitize_markdown_mermaid(
            enrich_standard_operating_procedure(
                existing_sop=sop_doc.content,
                transcript_text=transcript_text,
                app_name=sess.workspace.name,
                session_name=sess.name,
                sme_name=sess.sme_name or "SME",
                visual_frames=visual_frames,
            )
        )
    except Exception as exc:
        sess.error_message = f"AI SOP enrichment failed cleanly (select a fast Flash model in Settings): {str(exc)[:260]}"
        sess.save(update_fields=["error_message", "updated_at"])
        return redirect(f"/sessions/{sess.id}/?tab=sop")
    diff_res = calculate_diff(sop_doc.content, enriched_md)
    sop_doc.content = enriched_md
    sop_doc.version += 1
    sop_doc.save(update_fields=["content", "version", "updated_at"])
    Revision.objects.create(
        document=sop_doc,
        version=sop_doc.version,
        content=enriched_md,
        author=request.user.username,
        change_summary="Enriched Technical SOP with verification assertions, troubleshooting matrix & rollback commands.",
        diff_content=diff_res["diff_text"],
    )
    return redirect(f"/sessions/{sess.id}/?tab=sop")


@require_POST
@login_required
def workspace_copilot_api(request, workspace_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        return JsonResponse({"success": False, "error": "Invalid JSON body"}, status=400)

    question = (body.get("question") or "").strip()
    thread_id = body.get("thread_id")
    chat_history = body.get("history") or []
    if not question:
        return JsonResponse({"success": False, "error": "Question cannot be empty"}, status=400)

    thread = None
    if thread_id:
        thread = WorkspaceChatThread.objects.filter(
            id=int(thread_id), workspace=workspace, user=request.user
        ).first()
        if thread and not chat_history:
            chat_history = [
                {"role": m.role, "content": m.content}
                for m in thread.messages.order_by("id")
            ]

    sessions_ctx = []
    for s in workspace.sessions.prefetch_related("transcript_segments", "documents").order_by("id"):
        t_txt = _get_best_session_transcript_text(s)
        sop_d = s.documents.filter(doc_type="SOP").first()
        sessions_ctx.append(
            {
                "name": s.name,
                "status": s.status,
                "transcript": t_txt,
                "sop": sop_d.content if sop_d else "",
            }
        )

    tud_doc = workspace.documents.filter(doc_type__in=["TUD", "SUD"], session__isnull=True).first()
    try:
        res = workspace_copilot_qa(
            workspace_name=workspace.name,
            workspace_domain=workspace.domain,
            question=question,
            sessions_context=sessions_ctx,
            tud_content=tud_doc.content if tud_doc else "",
            chat_history=chat_history,
        )
        ans_md = res["answer_markdown"]
        model_used = res.get("model_used", "")

        if thread is None:
            clean_title = " ".join(question.split())[:76] or "Workspace Chat"
            thread = WorkspaceChatThread.objects.create(
                workspace=workspace,
                user=request.user,
                title=clean_title,
            )
        WorkspaceChatMessage.objects.create(thread=thread, role="user", content=question)
        WorkspaceChatMessage.objects.create(
            thread=thread, role="assistant", content=ans_md, model_used=model_used
        )
        thread.save(update_fields=["updated_at"])

        return JsonResponse(
            {
                "success": True,
                "answer_markdown": ans_md,
                "model_used": model_used,
                "thread": {
                    "id": thread.id,
                    "title": thread.title,
                    "message_count": thread.messages.count(),
                    "updated_at": thread.updated_at.strftime("%b %d, %H:%M"),
                },
            }
        )
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=500)


@login_required
def workspace_chat_threads_api(request, workspace_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    threads = [
        {
            "id": th.id,
            "title": th.title,
            "message_count": th.messages.count(),
            "updated_at": th.updated_at.strftime("%b %d, %H:%M"),
        }
        for th in workspace.chat_threads.filter(user=request.user).prefetch_related("messages").order_by("-updated_at", "-id")[:30]
    ]
    return JsonResponse({"success": True, "threads": threads})


@login_required
def workspace_chat_thread_detail_api(request, workspace_id: int, thread_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    thread = get_object_or_404(
        WorkspaceChatThread, id=thread_id, workspace=workspace, user=request.user
    )
    msgs = [
        {
            "id": m.id,
            "role": m.role,
            "content": m.content,
            "model_used": m.model_used,
            "created_at": m.created_at.strftime("%b %d, %H:%M"),
        }
        for m in thread.messages.order_by("id")
    ]
    return JsonResponse(
        {
            "success": True,
            "thread": {
                "id": thread.id,
                "title": thread.title,
                "updated_at": thread.updated_at.strftime("%b %d, %H:%M"),
            },
            "messages": msgs,
        }
    )


@require_POST
@login_required
def workspace_chat_thread_delete_api(request, workspace_id: int, thread_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    thread = get_object_or_404(
        WorkspaceChatThread, id=thread_id, workspace=workspace, user=request.user
    )
    thread.delete()
    return JsonResponse({"success": True})


@require_POST
@require_permission("can_create_session")
def generate_session_demo(request, session_id: int):
    sess = get_object_or_404(Session.objects.select_related("workspace"), id=session_id)
    sample = get_sample_demo_data(sess.workspace.name, sess.name, sess.sme_name or "SME")
    demo_segs = sample.get("transcript_segments", [])
    TranscriptSegment.objects.filter(session=sess).delete()
    for idx, seg in enumerate(demo_segs):
        TranscriptSegment.objects.create(
            session=sess,
            timestamp_seconds=float(seg.get("timestamp_seconds", 0.0)),
            timestamp_formatted=seg.get("timestamp_formatted", "00:00"),
            speaker=seg.get("speaker", sess.sme_name or "SME"),
            text=seg.get("text", ""),
            order_idx=idx,
        )
    trans_lines = [f"# Master Video Transcript: {sess.name}\n---\n"]
    for seg in demo_segs:
        trans_lines.append(f"**{seg['speaker']}** ({seg['timestamp_formatted']}): {seg['text']}\n")
    trans_md = "\n".join(trans_lines)
    t_doc = sess.documents.filter(doc_type="TRANSCRIPT").first()
    if t_doc:
        t_doc.content = trans_md
        t_doc.version += 1
        t_doc.save()
    else:
        Document.objects.create(
            workspace=sess.workspace,
            session=sess,
            doc_type="TRANSCRIPT",
            title=f"Master Transcript: {sess.name}",
            content=trans_md,
            version=1,
        )

    sop_md = sanitize_markdown_mermaid(sample.get("sop_content", ""))
    s_doc = sess.documents.filter(doc_type="SOP").first()
    if s_doc:
        s_doc.content = sop_md
        s_doc.version += 1
        s_doc.save()
    else:
        Document.objects.create(
            workspace=sess.workspace,
            session=sess,
            doc_type="SOP",
            title=f"Technical SOP: {sess.name}",
            content=sop_md,
            version=1,
        )
    sess.status = "transcribed"
    sess.save(update_fields=["status", "updated_at"])
    return redirect(f"/sessions/{sess.id}/")


@require_POST
@require_permission("can_create_session")
def delete_session(request, session_id: int):
    sess = get_object_or_404(Session, id=session_id)
    ws_id = sess.workspace_id
    sess.delete()
    return redirect(f"/workspaces/{ws_id}/")


# ==================== SERVE COMPRESSED DB MEDIA (WITH HTTP RANGE SUPPORT) ==================== #


@login_required
def serve_compressed_media(request, media_id: int):
    media = get_object_or_404(CompressedMedia, id=media_id)
    if media.compression_method == "ffmpeg_h264":
        raw_view = memoryview(media.data_blob)
    else:
        raw_view = memoryview(decompress_media_bytes(media))
    total_len = len(raw_view)

    range_header = request.META.get("HTTP_RANGE", "").strip()
    if range_header.startswith("bytes="):
        spec = range_header.replace("bytes=", "").split(",")[0].strip()
        start_s, _, end_s = spec.partition("-")
        try:
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else min(total_len - 1, start + 2 * 1024 * 1024 - 1)
            start = max(0, start)
            end = min(total_len - 1, end)
            if start <= end:
                chunk = bytes(raw_view[start : end + 1])
                resp = HttpResponse(chunk, status=206, content_type=media.mime_type)
                resp["Content-Range"] = f"bytes {start}-{end}/{total_len}"
                resp["Accept-Ranges"] = "bytes"
                resp["Content-Length"] = str(len(chunk))
                return resp
        except ValueError:
            pass

    resp = HttpResponse(bytes(raw_view), content_type=media.mime_type)
    resp["Accept-Ranges"] = "bytes"
    resp["Content-Length"] = str(total_len)
    resp["Cache-Control"] = "private, max-age=3600"
    return resp


# ==================== DOCUMENTS: EDIT, COPILOT, EXPORT & APPROVAL ==================== #


@require_POST
@require_permission("can_edit_docs", json_error=True)
def update_document(request, doc_id: int):
    doc = get_object_or_404(Document, id=doc_id)
    content = request.POST.get("content") or ""
    change_notes = request.POST.get("change_notes") or "Manual editor update"
    if not content.strip():
        return JsonResponse({"success": False, "error": "Document content cannot be empty."}, status=400)

    new_content = sanitize_markdown_mermaid(content)
    diff_res = calculate_diff(doc.content, new_content)

    doc.content = new_content
    doc.version += 1
    doc.save(update_fields=["content", "version", "updated_at"])

    Revision.objects.create(
        document=doc,
        version=doc.version,
        content=new_content,
        author=request.user.username,
        change_summary=f"{change_notes} ({diff_res['summary']})",
        diff_content=diff_res["diff_text"],
    )

    if doc.session_id:
        return redirect(f"/sessions/{doc.session_id}/")
    if doc.workspace_id:
        return redirect(f"/workspaces/{doc.workspace_id}/?tab=tud")
    return redirect("/")


@require_POST
@require_permission("can_use_copilot", json_error=True)
def copilot_edit_document(request, doc_id: int):
    doc = get_object_or_404(Document.objects.select_related("workspace", "session"), id=doc_id)
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        return JsonResponse({"success": False, "error": "Invalid JSON payload"}, status=400)

    instruction = (body.get("instruction") or "").strip()
    current_content = body.get("current_content") or doc.content
    if not instruction:
        return JsonResponse({"success": False, "error": "Instruction cannot be empty"}, status=400)

    frames = []
    if doc.session_id:
        for fm in CompressedMedia.objects.filter(session_id=doc.session_id, asset_kind="frame")[:12]:
            frames.append(
                {
                    "image_path": f"/media/db/{fm.id}/",
                    "timestamp_formatted": format_seconds(fm.timestamp_seconds or 0),
                    "visual_summary": "Captured frame from compressed DB archive",
                }
            )
    elif doc.workspace_id:
        for fm in CompressedMedia.objects.filter(
            session__workspace_id=doc.workspace_id, asset_kind="frame"
        )[:12]:
            frames.append(
                {
                    "image_path": f"/media/db/{fm.id}/",
                    "timestamp_formatted": format_seconds(fm.timestamp_seconds or 0),
                    "visual_summary": f"Session '{fm.session.name}' frame",
                }
            )

    try:
        res = copilot_agent_edit(
            doc_title=doc.title,
            doc_type=doc.doc_type,
            current_content=current_content,
            user_instruction=instruction,
            context_info={
                "app_name": doc.workspace.name if doc.workspace else "Workspace",
                "session_name": doc.session.name if doc.session else "Workspace TUD",
                "screenshots": frames,
            },
        )
        updated_md = sanitize_markdown_mermaid(res.get("updated_content", current_content))
        summary = res.get("change_summary") or res.get("agent_response") or "Applied requested changes."
        return JsonResponse(
            {"success": True, "updated_content": updated_md, "summary": summary}
        )
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=500)


@login_required
def export_document(request, doc_id: int, fmt: str):
    doc = get_object_or_404(Document.objects.select_related("workspace", "session"), id=doc_id)
    ws_name = doc.workspace.name if doc.workspace else "Workspace"
    label = "Workspace_TUD" if not doc.session else re.sub(r"[^a-zA-Z0-9_-]", "_", doc.session.name)
    safe_ws = re.sub(r"[^a-zA-Z0-9_-]", "_", ws_name)
    base_filename = f"{safe_ws}_{label}_{doc.doc_type}_v{doc.version}"

    fmt_lower = fmt.lower()
    if fmt_lower == "md":
        resp = HttpResponse(doc.content, content_type="text/markdown; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{base_filename}.md"'
        return resp
    if fmt_lower == "docx":
        buf = markdown_to_docx(doc.title, doc.content, ws_name, doc.doc_type, doc.version)
        resp = FileResponse(
            buf,
            as_attachment=True,
            filename=f"{base_filename}.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        return resp
    if fmt_lower == "pdf":
        buf = markdown_to_pdf(doc.title, doc.content, ws_name, doc.doc_type, doc.version)
        resp = FileResponse(
            buf,
            as_attachment=True,
            filename=f"{base_filename}.pdf",
            content_type="application/pdf",
        )
        return resp
    raise Http404("Unsupported export format")


@require_POST
@require_permission("can_request_approval")
def request_document_approval(request, doc_id: int):
    doc = get_object_or_404(Document.objects.select_related("workspace", "session"), id=doc_id)
    sme_email = (request.POST.get("sme_email") or "").strip()
    sme_name = (request.POST.get("sme_name") or "SME").strip()
    notes = (request.POST.get("notes") or "").strip()

    if not sme_email:
        return redirect("/")

    token = str(uuid.uuid4())
    ApprovalRequest.objects.create(
        document=doc,
        workspace=doc.workspace,
        session=doc.session,
        token=token,
        sme_email=sme_email,
        sme_name=sme_name,
        status="pending",
        comments=notes,
        requested_by=request.user.username,
    )
    doc.status = "pending_approval"
    doc.save(update_fields=["status", "updated_at"])

    base_url = get_setting("base_url", request.build_absolute_uri("/").rstrip("/")).rstrip("/")
    review_url = f"{base_url}/review/{token}/"
    latest_rev = doc.revisions.first()

    send_sme_approval_email(
        sme_email=sme_email,
        sme_name=sme_name,
        app_name=doc.workspace.name if doc.workspace else "Workspace",
        session_name=doc.session.name if doc.session else "Workspace TUD",
        doc_title=doc.title,
        doc_type=doc.doc_type,
        version=doc.version,
        change_summary=latest_rev.change_summary if latest_rev else "Document review requested",
        notes=notes,
        review_url=review_url,
    )

    if doc.session_id:
        return redirect(f"/sessions/{doc.session_id}/?approval_sent=1")
    if doc.workspace_id:
        return redirect(f"/workspaces/{doc.workspace_id}/?tab=tud&approval_sent=1")
    return redirect("/")


def sme_review_view(request, token: str):
    req_obj = get_object_or_404(
        ApprovalRequest.objects.select_related("document", "workspace", "session"),
        token=token,
    )
    doc = req_obj.document
    latest_rev = doc.revisions.first()
    diff_html = format_diff_html(latest_rev.diff_content) if latest_rev and latest_rev.diff_content else None

    if request.method == "POST":
        action = request.POST.get("action")
        comments = (request.POST.get("comments") or "").strip()
        if action in ("approve", "changes_requested"):
            new_status = "approved" if action == "approve" else "changes_requested"
            req_obj.status = new_status
            req_obj.comments = comments
            req_obj.responded_at = timezone.now()
            req_obj.save(update_fields=["status", "comments", "responded_at"])

            doc.status = new_status
            doc.save(update_fields=["status", "updated_at"])

            if req_obj.session_id:
                req_obj.session.status = new_status
                req_obj.session.save(update_fields=["status", "updated_at"])

            return redirect(f"/review/{token}/?submitted=1")

    return render(
        request,
        "core/sme_review.html",
        {
            "approval": req_obj,
            "document": doc,
            "diff_html": diff_html,
            "submitted": request.GET.get("submitted") == "1",
        },
    )


# ==================== SETTINGS & RBAC MANAGEMENT ==================== #


@require_permission("can_manage_settings")
def settings_view(request):
    if request.method == "POST":
        secret_keys = {"gemini_api_key", "smtp_password"}
        for key in DEFAULT_SETTINGS.keys():
            val = request.POST.get(key)
            if val is not None:
                cleaned = val.strip()
                if key in secret_keys and ("••••" in cleaned or cleaned == ""):
                    continue
                set_setting(key, cleaned, is_secret=(key in secret_keys))
        return redirect("/settings/?saved=1")

    users = User.objects.select_related("profile").order_by("id")
    all_cfg = get_all_settings()
    available_models = list(RECOMMENDED_MODELS)
    cfg_primary = all_cfg.get("gemini_model", {}).get("value") or ""
    cfg_fallback = all_cfg.get("gemini_fallback_model", {}).get("value") or ""
    for m in (cfg_primary, cfg_fallback):
        if m and m not in available_models:
            available_models.append(m)

    return render(
        request,
        "core/settings.html",
        {
            "settings": all_cfg,
            "available_models": available_models,
            "users_list": users,
            "role_choices": ROLE_CHOICES,
            "saved": request.GET.get("saved") == "1",
            "user_msg": request.GET.get("user_msg", ""),
            "user_err": request.GET.get("user_err", ""),
        },
    )


@require_POST
@require_permission("can_manage_settings", json_error=True)
def fetch_gemini_models_api(request):
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        body = {}
    api_key = (body.get("api_key") or "").strip()
    if "••••" in api_key or not api_key:
        api_key = get_setting("gemini_api_key")
    try:
        models = list_available_gemini_models(api_key)
        return JsonResponse({"success": True, "models": models})
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)


@require_POST
@require_permission("can_manage_settings", json_error=True)
def test_gemini_api(request):
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        body = {}
    api_key = (body.get("api_key") or "").strip()
    if "••••" in api_key or not api_key:
        api_key = get_setting("gemini_api_key")
    model = (body.get("model") or "").strip() or get_setting("gemini_model")
    return JsonResponse(test_gemini_connection(api_key, model))


@require_POST
@require_permission("can_manage_settings", json_error=True)
def test_smtp_api(request):
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        body = {}
    pw = (body.get("password") or "").strip()
    if "••••" in pw or not pw:
        pw = get_setting("smtp_password")
    res = test_smtp_connection(
        host=(body.get("host") or get_setting("smtp_host")),
        port=int(body.get("port") or get_setting("smtp_port", "587")),
        user=(body.get("user") or get_setting("smtp_user")),
        password=pw,
        use_tls=bool(body.get("use_tls", True)),
        to_email=(body.get("to_email") or get_setting("smtp_user")),
    )
    return JsonResponse(res)


@require_POST
@require_permission("can_manage_settings")
def create_user_view(request):
    username = (request.POST.get("username") or "").strip()
    password = request.POST.get("password") or ""
    full_name = (request.POST.get("full_name") or "").strip()
    email = (request.POST.get("email") or "").strip()
    role = request.POST.get("role") or "readonly"
    is_super = request.POST.get("is_superuser") == "on"

    if len(username) < 2 or len(password) < 6:
        return redirect("/settings/?user_err=Username+(2%2B)+and+password+(6%2B)+are+required")
    if User.objects.filter(username=username).exists():
        return redirect(f"/settings/?user_err={quote('Username already exists')}")

    if is_super:
        u = User.objects.create_superuser(
            username=username, email=email, password=password, first_name=full_name or username
        )
        UserProfile.objects.update_or_create(user=u, defaults={"role": "admin"})
    else:
        u = User.objects.create_user(
            username=username,
            email=email,
            password=password,
            first_name=full_name or username,
            is_staff=(role == "admin"),
        )
        valid_role = role if role in ROLE_LABELS else "readonly"
        UserProfile.objects.update_or_create(user=u, defaults={"role": valid_role})

    return redirect(f"/settings/?user_msg={quote(f'Created account {username}')}")


@require_POST
@require_permission("can_manage_settings")
def update_user_role_view(request, user_id: int):
    target = get_object_or_404(User, id=user_id)
    role = request.POST.get("role") or "readonly"
    if role not in ROLE_LABELS:
        role = "readonly"
    if not target.is_superuser:
        UserProfile.objects.update_or_create(user=target, defaults={"role": role})
        target.is_staff = role == "admin"
        target.save(update_fields=["is_staff"])
    return redirect(f"/settings/?user_msg={quote(f'Updated role for {target.username}')}")


@require_POST
@require_permission("can_manage_settings")
def delete_user_view(request, user_id: int):
    target = get_object_or_404(User, id=user_id)
    if target.id == request.user.id:
        return redirect("/settings/?user_err=Cannot+delete+currently+logged-in+user")
    if target.is_superuser and User.objects.filter(is_superuser=True).count() <= 1:
        return redirect("/settings/?user_err=Cannot+delete+the+last+superuser")
    target.delete()
    return redirect("/settings/?user_msg=User+deleted")


# ==================== TRANSCRIPT REFINEMENT ==================== #


@require_POST
@require_permission("can_process_ai")
def refine_session_transcript(request, session_id: int):
    sess = get_object_or_404(Session.objects.select_related("workspace"), id=session_id)
    trans_doc = sess.documents.filter(doc_type="TRANSCRIPT").first()
    if not trans_doc or not trans_doc.content.strip():
        return redirect(f"/sessions/{sess.id}/?tab=transcript")

    all_frames = list(sess.media_assets.filter(asset_kind="frame"))
    if len(all_frames) > 40:
        step = len(all_frames) / 40.0
        all_frames = [all_frames[int(i * step)] for i in range(40)]
    frames = []
    for fm in all_frames:
        frames.append(
            {
                "image_path": f"/media/db/{fm.id}/",
                "timestamp_formatted": format_seconds(fm.timestamp_seconds or 0),
                "visual_summary": "Captured video frame",
            }
        )

    try:
        refined_md = refine_transcript_document(
            app_name=sess.workspace.name,
            session_name=sess.name,
            sme_name=sess.sme_name or "SME",
            sme_email=sess.sme_email or "",
            duration=sess.duration,
            raw_transcript_md=trans_doc.content,
            frames=frames,
        )
        diff_res = calculate_diff(trans_doc.content, refined_md)
        trans_doc.content = refined_md
        trans_doc.version += 1
        trans_doc.save(update_fields=["content", "version", "updated_at"])
        Revision.objects.create(
            document=trans_doc,
            version=trans_doc.version,
            content=refined_md,
            author=request.user.username,
            change_summary="AI editorial refinement to chaptered technical transcript standard.",
            diff_content=diff_res["diff_text"],
        )
    except Exception as exc:
        sess.error_message = f"Transcript refinement failed cleanly: {str(exc)[:260]}"
        sess.save(update_fields=["error_message", "updated_at"])

    return redirect(f"/sessions/{sess.id}/?tab=transcript")


# ==================== TECHNICAL ASSESSMENTS (90% PASS & SME ANSWER KEY) ==================== #


def _strip_answer_keys(questions: list) -> list:
    """Returns learner-safe question objects containing ZERO answer keys or explanations."""
    sanitized = []
    for q in questions or []:
        item = {
            "id": q.get("id"),
            "type": q.get("type"),
            "topic": q.get("topic", ""),
            "scenario": q.get("scenario", ""),
            "question": q.get("question", ""),
            "is_multi": bool(q.get("is_multi", q.get("type") == "multi_select")),
        }
        if q.get("type") == "matching":
            item["left_items"] = q.get("left_items", [])
            item["right_items"] = q.get("right_items", [])
        else:
            item["options"] = q.get("options", [])
        sanitized.append(item)
    return sanitized


@require_POST
@require_permission("can_manage_assessments")
def generate_workspace_assessment_view(request, workspace_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    session_ids_raw = request.POST.getlist("session_ids")
    session_ids = [int(x) for x in session_ids_raw if str(x).isdigit()]
    title = (request.POST.get("title") or "").strip() or f"{workspace.name} — Technical Certification Assessment"
    try:
        q_count = max(4, min(25, int(request.POST.get("question_count") or 12)))
    except ValueError:
        q_count = 12
    try:
        pass_pct = max(50, min(100, int(request.POST.get("pass_percentage") or 90)))
    except ValueError:
        pass_pct = 90

    qs = workspace.sessions.prefetch_related("transcript_segments", "documents").order_by("id")
    if session_ids:
        qs = qs.filter(id__in=session_ids)

    knowledge_sources = []
    for s in qs:
        segs = list(s.transcript_segments.all())
        if segs:
            t_txt = "\n".join(f"[{seg.timestamp_formatted}] {seg.speaker}: {seg.text}" for seg in segs)
        else:
            td = s.documents.filter(doc_type="TRANSCRIPT").first()
            t_txt = td.content if td else ""
        sop_d = s.documents.filter(doc_type="SOP").first()
        if t_txt.strip() or (sop_d and sop_d.content.strip()):
            knowledge_sources.append(
                {
                    "name": s.name,
                    "transcript": t_txt,
                    "sop": sop_d.content if sop_d else "",
                }
            )

    tud_doc = workspace.documents.filter(doc_type__in=["TUD", "SUD"], session__isnull=True).first()
    tud_text = tud_doc.content if tud_doc else ""

    if not knowledge_sources and not tud_text.strip():
        return redirect(f"/workspaces/{workspace.id}/?tab=assessments&error=Generate+transcripts,+SOPs,+or+TUD+first.")

    try:
        questions = generate_workspace_assessment(
            workspace_name=workspace.name,
            workspace_domain=workspace.domain,
            knowledge_sources=knowledge_sources,
            tud_content=tud_text,
            question_count=q_count,
        )
    except Exception as exc:
        return redirect(f"/workspaces/{workspace.id}/?tab=assessments&error={quote(str(exc)[:260])}")

    assess = Assessment.objects.create(
        workspace=workspace,
        title=title,
        description=f"Synthesized from {len(knowledge_sources)} session(s) (Transcripts, SOPs) and Workspace TUD. Passing score required: {pass_pct}%.",
        pass_percentage=pass_pct,
        questions_json=questions,
        created_by=request.user,
    )
    return redirect(f"/assessments/{assess.id}/")


@login_required
def take_assessment_view(request, assessment_id: int):
    assess = get_object_or_404(Assessment.objects.select_related("workspace"), id=assessment_id)
    full_questions = assess.questions_json or []
    latest_attempt = None

    if request.method == "POST":
        total = len(full_questions)
        correct = 0
        submitted_answers = {}

        for q in full_questions:
            qid = q.get("id")
            qtype = q.get("type")
            if qtype == "matching":
                left_items = q.get("left_items", [])
                expected = q.get("correct_matches", {})
                user_map = {}
                all_right = True
                for l_idx in range(len(left_items)):
                    raw_val = request.POST.get(f"q_{qid}_m_{l_idx}", "")
                    user_map[str(l_idx)] = raw_val
                    try:
                        if int(raw_val) != int(expected.get(str(l_idx), -1)):
                            all_right = False
                    except ValueError:
                        all_right = False
                submitted_answers[qid] = user_map
                if all_right and left_items:
                    correct += 1
            elif q.get("is_multi") or qtype == "multi_select":
                picked = sorted({int(x) for x in request.POST.getlist(f"q_{qid}") if str(x).isdigit()})
                expected_set = sorted({int(x) for x in (q.get("correct_answers") or [])})
                submitted_answers[qid] = picked
                if picked == expected_set and expected_set:
                    correct += 1
            else:
                raw_choice = request.POST.get(f"q_{qid}", "")
                submitted_answers[qid] = raw_choice
                try:
                    if int(raw_choice) == int(q.get("correct_answer", -1)):
                        correct += 1
                except ValueError:
                    pass

        score_pct = round((correct / total) * 100.0, 1) if total > 0 else 0.0
        passed = score_pct >= float(assess.pass_percentage)
        latest_attempt = AssessmentAttempt.objects.create(
            assessment=assess,
            user=request.user,
            answers_json=submitted_answers,
            score_percent=score_pct,
            correct_count=correct,
            total_count=total,
            passed=passed,
        )

    past_attempts = AssessmentAttempt.objects.filter(assessment=assess, user=request.user)[:10]
    if latest_attempt is None and past_attempts:
        latest_attempt = past_attempts[0]

    return render(
        request,
        "core/assessment_take.html",
        {
            "assessment": assess,
            "workspace": assess.workspace,
            "questions": _strip_answer_keys(full_questions),
            "latest_attempt": latest_attempt,
            "past_attempts": past_attempts,
        },
    )


def _format_answer_key_markdown(assess: Assessment) -> str:
    lines = [
        f"# Official SME Answer Key: {assess.title}\n",
        f"**Workspace:** {assess.workspace.name}  ",
        f"**Pass Threshold:** {assess.pass_percentage}% Required  ",
        f"**Total Questions:** {len(assess.questions_json or [])}  \n---\n",
    ]
    for idx, q in enumerate(assess.questions_json or [], start=1):
        qtype = q.get("type", "single_choice").replace("_", " ").title()
        lines.append(f"## Question {idx} [{qtype}] — {q.get('topic', '')}\n")
        if q.get("scenario"):
            lines.append(f"> **Case Study Scenario:** {q['scenario']}\n")
        lines.append(f"**Prompt:** {q.get('question', '')}\n")

        if q.get("type") == "matching":
            lines.append("| Left Item | Correct Match |")
            lines.append("| --- | --- |")
            lefts = q.get("left_items", [])
            rights = q.get("right_items", [])
            matches = q.get("correct_matches", {})
            for li, l_txt in enumerate(lefts):
                ri = matches.get(str(li), 0)
                r_txt = rights[ri] if 0 <= ri < len(rights) else ""
                lines.append(f"| {l_txt} | **{r_txt}** |")
            lines.append("")
        else:
            opts = q.get("options", [])
            is_multi = bool(q.get("is_multi") or q.get("type") == "multi_select")
            correct_set = set(q.get("correct_answers", [])) if is_multi else {q.get("correct_answer", 0)}
            for oi, opt in enumerate(opts):
                mark = "**[CORRECT]**" if oi in correct_set else "[ ]"
                lines.append(f"- {mark} {opt}")
            lines.append("")

        lines.append(f"**SME Rationale:** {q.get('explanation', '')}  ")
        lines.append(f"**Source Citation:** {q.get('source_ref', '')}\n\n---\n")
    return "\n".join(lines)


@require_permission("can_view_answer_key")
def assessment_answer_key_view(request, assessment_id: int):
    assess = get_object_or_404(Assessment.objects.select_related("workspace"), id=assessment_id)
    enriched_questions = []
    for idx, q in enumerate(assess.questions_json or [], start=1):
        item = dict(q)
        item["number"] = idx
        if q.get("type") == "matching":
            lefts = q.get("left_items", [])
            rights = q.get("right_items", [])
            matches = q.get("correct_matches", {})
            item["match_pairs"] = [
                {
                    "left": l_txt,
                    "right": rights[matches.get(str(li), 0)]
                    if 0 <= matches.get(str(li), 0) < len(rights)
                    else "",
                }
                for li, l_txt in enumerate(lefts)
            ]
        else:
            is_multi = bool(q.get("is_multi") or q.get("type") == "multi_select")
            correct_set = set(q.get("correct_answers", [])) if is_multi else {q.get("correct_answer", 0)}
            item["option_rows"] = [
                {"text": opt, "is_correct": (oi in correct_set)}
                for oi, opt in enumerate(q.get("options", []))
            ]
        enriched_questions.append(item)

    attempts = assess.attempts.select_related("user").all()[:50]
    return render(
        request,
        "core/assessment_answer_key.html",
        {
            "assessment": assess,
            "workspace": assess.workspace,
            "questions": enriched_questions,
            "attempts": attempts,
        },
    )


@require_permission("can_view_answer_key")
def export_assessment_answer_key(request, assessment_id: int, fmt: str):
    assess = get_object_or_404(Assessment.objects.select_related("workspace"), id=assessment_id)
    md = _format_answer_key_markdown(assess)
    safe_ws = re.sub(r"[^a-zA-Z0-9_-]", "_", assess.workspace.name)
    fname = f"{safe_ws}_SME_Answer_Key_A{assess.id}"

    f_lower = fmt.lower()
    if f_lower == "md":
        resp = HttpResponse(md, content_type="text/markdown; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{fname}.md"'
        return resp
    if f_lower == "docx":
        buf = markdown_to_docx(assess.title, md, assess.workspace.name, "SME_ANSWER_KEY", 1)
        return FileResponse(buf, as_attachment=True, filename=f"{fname}.docx")
    if f_lower == "pdf":
        buf = markdown_to_pdf(assess.title, md, assess.workspace.name, "SME_ANSWER_KEY", 1)
        return FileResponse(buf, as_attachment=True, filename=f"{fname}.pdf")
    raise Http404("Unsupported export format")


@require_POST
@require_permission("can_manage_assessments")
def delete_assessment_view(request, assessment_id: int):
    assess = get_object_or_404(Assessment, id=assessment_id)
    ws_id = assess.workspace_id
    assess.delete()
    return redirect(f"/workspaces/{ws_id}/?tab=assessments")
