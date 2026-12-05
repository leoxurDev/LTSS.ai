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
from django.db.models import Q, Sum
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
from app.services.export_service import (
    generate_certificate_pdf,
    markdown_to_docx,
    markdown_to_pdf,
)
from app.services.gemini_service import (
    RECOMMENDED_MODELS,
    copilot_agent_edit,
    enrich_standard_operating_procedure,
    extract_relevant_topics_from_sessions,
    generate_application_system_understanding_document,
    generate_standard_operating_procedure,
    generate_workspace_assessment,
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
    Course,
    CourseAssignment,
    CourseCertificate,
    CourseProgress,
    Document,
    Revision,
    Session,
    TranscriptSegment,
    UserProfile,
    Workspace,
    WorkspaceChatMessage,
    WorkspaceChatThread,
)
from core.permissions import (
    ROLE_LABELS,
    get_user_permissions,
    get_user_role,
    require_permission,
)
from core.services.course_builder import (
    build_and_freeze_course_snapshot,
    get_course_pending_updates,
    hydrate_frozen_course_modules,
)
from core.services.i18n_service import (
    SUPPORTED_LANGUAGES,
    batch_translate_course_cards,
    batch_translate_labels_cached,
    build_video_dub_cues,
    build_webvtt_subtitles,
    get_active_language_code,
    get_language_meta,
    get_ui_strings,
    needs_translation_api,
    normalize_language_code,
    prewarm_course_translations_async,
    prewarm_language_switch_async,
    seed_markdown_translation,
    set_user_language,
    translate_assessment_questions_cached,
    translate_audio_overview_cached,
    translate_course_metadata_cached,
    translate_flashcards_cached,
    translate_markdown_cached,
    translate_plain_text_cached,
    translate_segments_cached,
)
from core.services.media_compression import (
    MAX_UPLOAD_BYTES,
    compress_and_store_video,
    compress_and_store_video_with_auto_split,
    decompress_media_bytes,
    validate_media_size_under_limit,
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
    if get_user_role(request.user) == "learner":
        return redirect("/courses/")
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
    if get_user_role(request.user) == "learner":
        return redirect("/courses/")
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

    workspace_course = Course.objects.filter(workspace=workspace).first()
    course_pending_updates = (
        get_course_pending_updates(workspace_course)
        if workspace_course
        else {"has_updates": False, "changes": [], "summary": ""}
    )
    assignable_users = (
        User.objects.filter(is_active=True)
        .select_related("profile")
        .order_by("first_name", "username")
    )
    active_lang = get_active_language_code(request.user, request)
    display_tud_content = (
        translate_markdown_cached(tud_doc.content, active_lang, kind="tud", cache_only=True)
        if tud_doc
        else ""
    )
    tud_needs_hydration = bool(
        tud_doc and needs_translation_api(tud_doc.content, active_lang, prefix="md:tud")
    )

    return render(
        request,
        "core/workspace_detail.html",
        {
            "workspace": workspace,
            "sessions": sessions,
            "transcribed_sessions": transcribed_sessions,
            "tud_doc": tud_doc,
            "display_tud_content": display_tud_content,
            "needs_live_hydration": tud_needs_hydration,
            "revisions": revisions,
            "latest_approval": latest_approval,
            "assessment_rows": assessment_rows,
            "workspace_course": workspace_course,
            "course_pending_updates": course_pending_updates,
            "assignable_users": assignable_users,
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

    active_lang = get_active_language_code(request.user, request)
    try:
        raw_md = generate_application_system_understanding_document(
            app_name=workspace.name,
            app_description=workspace.description or workspace.domain,
            selected_sessions=sessions_data,
            focus_topics=final_focus,
            sme_lead=request.user.username,
            target_language=active_lang,
        )
    except Exception as exc:
        return redirect(f"/workspaces/{workspace.id}/?tab=tud&error={quote(str(exc)[:260])}")
    tud_md = sanitize_markdown_mermaid(raw_md)
    seed_markdown_translation(tud_md, active_lang, kind="tud")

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
            validate_media_size_under_limit(os.path.getsize(tmp_path), filename)
            set_processing_progress(
                session_id,
                1,
                "Compressing & Checking Video Parts",
                f"Checking duration (auto-splitting >1h into parts) & compressing {filename}...",
                45,
            )
            compress_and_store_video_with_auto_split(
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
            validate_media_size_under_limit(
                os.path.getsize(dl_path), f"session_{session_id}_gdrive.mp4"
            )
            set_processing_progress(
                session_id, 2, "Compressing Video into DB", "FFmpeg H.264 compressing video into DB (auto-splitting >1h)...", 65
            )
            compress_and_store_video_with_auto_split(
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
            validate_media_size_under_limit(os.path.getsize(saved_path), file_name)
            if dur_sec > 0:
                Session.objects.filter(id=session_id).update(duration=format_seconds(dur_sec))
                sess.duration = format_seconds(dur_sec)
            set_processing_progress(
                session_id,
                2,
                "Compressing Video into DB",
                f"Checking >1h split & transcoding {file_name} with FFmpeg H.264...",
                65,
            )
            compress_and_store_video_with_auto_split(
                sess,
                saved_path,
                file_name,
                delete_source=True,
                known_duration_seconds=dur_sec,
            )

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
        validate_media_size_under_limit(uploaded_file.size, uploaded_file.name)
        ext = os.path.splitext(uploaded_file.name)[1] or ".mp4"
        fd, tmp_path = tempfile.mkstemp(suffix=ext, prefix=f"ltss_up_{sess.id}_")
        os.close(fd)
        with open(tmp_path, "wb") as f:
            for chunk in uploaded_file.chunks():
                f.write(chunk)

        if os.path.getsize(tmp_path) <= 5 * 1024 * 1024:
            compress_and_store_video_with_auto_split(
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


@login_required
def session_detail(request, session_id: int):
    if get_user_role(request.user) == "learner":
        return redirect("/courses/")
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
    active_lang = get_active_language_code(request.user, request)
    display_transcript_content = (
        translate_markdown_cached(transcript_doc.content, active_lang, kind="transcript", cache_only=True)
        if transcript_doc
        else ""
    )
    display_sop_content = (
        translate_markdown_cached(sop_doc.content, active_lang, kind="sop", cache_only=True)
        if sop_doc
        else ""
    )
    sess_needs_hydration = bool(
        (transcript_doc and needs_translation_api(transcript_doc.content, active_lang, prefix="md:transcript"))
        or (sop_doc and needs_translation_api(sop_doc.content, active_lang, prefix="md:sop"))
    )

    return render(
        request,
        "core/session_detail.html",
        {
            "session": sess,
            "workspace": sess.workspace,
            "transcript_doc": transcript_doc,
            "sop_doc": sop_doc,
            "display_transcript_content": display_transcript_content,
            "display_sop_content": display_sop_content,
            "needs_live_hydration": sess_needs_hydration,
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
    active_lang = get_active_language_code(request.user, request)
    t = threading.Thread(
        target=execute_ai_pipeline,
        args=(session_id, active_lang),
        daemon=True,
    )
    t.start()
    return JsonResponse({"success": True, "session_id": session_id})


@login_required
def session_progress(request, session_id: int):
    sess = get_object_or_404(Session, id=session_id)
    prog = PROCESSING_PROGRESS.get(session_id)
    if prog:
        prog = dict(prog)
        if prog.get("status") == "processing":
            now_ts = datetime.datetime.now().timestamp()
            start_ts = prog.get("start_time") or now_ts
            elapsed = max(0, int(now_ts - start_ts))
            eta_total = max(25, int(prog.get("estimated_total_seconds") or 48))
            prog["elapsed_seconds"] = elapsed
            prog["estimated_total_seconds"] = eta_total
            prog["estimated_remaining_seconds"] = max(0, eta_total - elapsed)
    else:
        elapsed = max(0, int((timezone.now() - sess.updated_at).total_seconds())) if sess.updated_at else 0
        if sess.status == "error":
            prog = {
                "status": "error",
                "stage": 1,
                "stage_name": "Error",
                "details": sess.error_message,
                "percent": 0,
                "elapsed_seconds": elapsed,
                "estimated_total_seconds": 0,
                "estimated_remaining_seconds": 0,
                "error": sess.error_message,
            }
        elif sess.status in ("uploaded", "transcribed", "completed", "approved"):
            prog = {
                "status": "completed",
                "stage": 4,
                "stage_name": "Complete",
                "details": "Ready",
                "percent": 100,
                "elapsed_seconds": elapsed,
                "estimated_total_seconds": 0,
                "estimated_remaining_seconds": 0,
                "error": None,
            }
        elif sess.status == "uploading":
            eta_total = 40
            prog = {
                "status": "processing",
                "stage": 1,
                "stage_name": "Ingesting & Compressing Media",
                "details": "Downloading & compressing video into DB...",
                "percent": 25,
                "elapsed_seconds": elapsed,
                "estimated_total_seconds": eta_total,
                "estimated_remaining_seconds": max(0, eta_total - elapsed),
                "error": None,
            }
        else:
            prog = {
                "status": "idle",
                "stage": 0,
                "stage_name": "Idle",
                "details": "Waiting to start",
                "percent": 0,
                "elapsed_seconds": 0,
                "estimated_total_seconds": 48,
                "estimated_remaining_seconds": 48,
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

    active_lang = get_active_language_code(request.user, request)
    try:
        raw_sop = generate_standard_operating_procedure(
            transcript_text=transcript_text,
            app_name=sess.workspace.name,
            session_name=sess.name,
            sme_name=sess.sme_name or "SME",
            visual_frames=visual_frames,
            target_language=active_lang,
        )
    except Exception as exc:
        sess.error_message = f"AI SOP generation temporarily unavailable across fallback models (check model selection in Settings): {str(exc)[:260]}"
        sess.save(update_fields=["error_message", "updated_at"])
        return redirect(f"/sessions/{sess.id}/?tab=sop")
    sop_md = sanitize_markdown_mermaid(raw_sop)
    seed_markdown_translation(sop_md, active_lang, kind="sop")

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

    active_lang = get_active_language_code(request.user, request)
    try:
        enriched_md = sanitize_markdown_mermaid(
            enrich_standard_operating_procedure(
                existing_sop=sop_doc.content,
                transcript_text=transcript_text,
                app_name=sess.workspace.name,
                session_name=sess.name,
                sme_name=sess.sme_name or "SME",
                visual_frames=visual_frames,
                target_language=active_lang,
            )
        )
        seed_markdown_translation(enriched_md, active_lang, kind="sop")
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
    active_lang = get_active_language_code(request.user, request)
    try:
        res = workspace_copilot_qa(
            workspace_name=workspace.name,
            workspace_domain=workspace.domain,
            question=question,
            sessions_context=sessions_ctx,
            tud_content=tud_doc.content if tud_doc else "",
            chat_history=chat_history,
            target_language=active_lang,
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


@require_POST
@require_permission("can_upload_video")
def delete_compressed_media(request, media_id: int):
    media = get_object_or_404(CompressedMedia.objects.select_related("session"), id=media_id)
    sess_id = media.session_id
    TranscriptSegment.objects.filter(frame_media=media).update(frame_media=None, image_path="")
    media.delete()
    next_url = request.POST.get("next") or f"/sessions/{sess_id}/?tab=frames"
    return redirect(next_url if next_url.startswith("/") else f"/sessions/{sess_id}/?tab=frames")


@require_POST
@require_permission("can_upload_video")
def prune_session_unreferenced_frames(request, session_id: int):
    """Delete unwanted/unreferenced video frames, retaining only screenshots cited in SOP/TUD/Transcript."""
    sess = get_object_or_404(Session, id=session_id)
    cited_ids = set()
    for doc in Document.objects.filter(workspace=sess.workspace, doc_type__in=["SOP", "TUD", "SUD", "TRANSCRIPT"]):
        for m in re.findall(r"/media/db/(\d+)/", doc.content or ""):
            cited_ids.add(int(m))
    for seg_mid in sess.transcript_segments.filter(frame_media__isnull=False).values_list("frame_media_id", flat=True):
        if seg_mid:
            cited_ids.add(int(seg_mid))
    qs = CompressedMedia.objects.filter(session=sess, asset_kind="frame")
    if cited_ids:
        qs.exclude(id__in=cited_ids).delete()
    else:
        # Remove all frames beyond the top 4 if nothing was explicitly cited yet
        keep_ids = list(qs.values_list("id", flat=True)[:4])
        qs.exclude(id__in=keep_ids).delete()
    return redirect(f"/sessions/{sess.id}/?tab=frames")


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
    active_lang = get_active_language_code(request.user, request)
    doc_kind = "sop" if doc.doc_type == "SOP" else ("tud" if doc.doc_type in ("TUD", "SUD") else "transcript")
    export_content = translate_markdown_cached(doc.content, active_lang, kind=doc_kind)
    export_title = translate_plain_text_cached(doc.title, active_lang, kind="doc_title")
    ws_name = doc.workspace.name if doc.workspace else "Workspace"
    label = "Workspace_TUD" if not doc.session else re.sub(r"[^a-zA-Z0-9_-]", "_", doc.session.name)
    safe_ws = re.sub(r"[^a-zA-Z0-9_-]", "_", ws_name)
    lang_suffix = f"_{active_lang}" if active_lang != "en" else ""
    base_filename = f"{safe_ws}_{label}_{doc.doc_type}_v{doc.version}{lang_suffix}"

    fmt_lower = fmt.lower()
    if fmt_lower == "md":
        resp = HttpResponse(export_content, content_type="text/markdown; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{base_filename}.md"'
        return resp
    if fmt_lower == "docx":
        buf = markdown_to_docx(export_title, export_content, ws_name, doc.doc_type, doc.version)
        resp = FileResponse(
            buf,
            as_attachment=True,
            filename=f"{base_filename}.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        return resp
    if fmt_lower == "pdf":
        buf = markdown_to_pdf(export_title, export_content, ws_name, doc.doc_type, doc.version)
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
                if key == "default_language":
                    cleaned = normalize_language_code(cleaned)
                set_setting(key, cleaned, is_secret=(key in secret_keys))
        personal_lang = (request.POST.get("preferred_language") or "").strip()
        if personal_lang:
            set_user_language(request.user, personal_lang, request=request)
        return redirect("/settings/?saved=1")

    users = User.objects.select_related("profile").order_by("id")
    all_cfg = get_all_settings()
    available_models = list(RECOMMENDED_MODELS)
    cfg_primary = all_cfg.get("gemini_model", {}).get("value") or ""
    cfg_fallback = all_cfg.get("gemini_fallback_model", {}).get("value") or ""
    for m in (cfg_primary, cfg_fallback):
        if m and m not in available_models:
            available_models.append(m)

    prof, _ = UserProfile.objects.get_or_create(user=request.user)
    return render(
        request,
        "core/settings.html",
        {
            "settings": all_cfg,
            "available_models": available_models,
            "users_list": users,
            "role_choices": ROLE_CHOICES,
            "user_preferred_lang": normalize_language_code(prof.preferred_language),
            "saved": request.GET.get("saved") == "1",
            "user_msg": request.GET.get("user_msg", ""),
            "user_err": request.GET.get("user_err", ""),
        },
    )


@login_required
def preferences_view(request):
    """Universal Settings & Language Preferences accessible to ALL roles (Admin through Learner)."""
    prof, _ = UserProfile.objects.get_or_create(user=request.user)
    if request.method == "POST":
        chosen = request.POST.get("preferred_language") or "en"
        norm = set_user_language(request.user, chosen, request=request)
        prewarm_language_switch_async(request.user.id, norm)
        return redirect("/preferences/?saved=1")

    return render(
        request,
        "core/preferences.html",
        {
            "profile": prof,
            "current_lang": get_active_language_code(request.user, request),
            "saved": request.GET.get("saved") == "1",
        },
    )


@require_POST
def set_language_preference_api(request):
    """Instant global language switcher endpoint for any logged-in user (or login screen session)."""
    chosen = ""
    if request.content_type and "application/json" in request.content_type:
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
            chosen = body.get("language") or body.get("preferred_language") or ""
        except Exception:
            chosen = ""
    if not chosen:
        chosen = request.POST.get("language") or request.POST.get("preferred_language") or "en"

    norm = set_user_language(request.user, chosen, request=request)
    prewarm_language_switch_async(
        request.user.id if getattr(request.user, "is_authenticated", False) else None, norm
    )
    if (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or (request.content_type and "application/json" in request.content_type)
    ):
        return JsonResponse(
            {
                "success": True,
                "language": norm,
                "meta": get_language_meta(norm),
            }
        )
    next_url = (request.POST.get("next") or request.META.get("HTTP_REFERER") or "/").strip()
    if not next_url.startswith("/"):
        next_url = "/"
    return redirect(next_url)


@login_required
def session_subtitles_vtt(request, session_id: int):
    """Serve WebVTT subtitles translated into the viewer's chosen language."""
    sess = get_object_or_404(Session, id=session_id)
    active_lang = get_active_language_code(request.user, request)
    segs = list(sess.transcript_segments.all())
    translated = translate_segments_cached(segs, active_lang)
    vtt_text = build_webvtt_subtitles(translated)
    resp = HttpResponse(vtt_text, content_type="text/vtt; charset=utf-8")
    resp["Cache-Control"] = "no-store"
    return resp


@login_required
def session_dub_script_api(request, session_id: int):
    """Serve synchronized Web Speech dub cues and BCP-47 voice language for the video player."""
    sess = get_object_or_404(Session, id=session_id)
    active_lang = get_active_language_code(request.user, request)
    meta = get_language_meta(active_lang)
    segs = list(sess.transcript_segments.all())
    translated = translate_segments_cached(segs, active_lang)
    cues = build_video_dub_cues(translated)
    return JsonResponse(
        {
            "success": True,
            "language": active_lang,
            "bcp47": meta["bcp47"],
            "native_name": meta["native_name"],
            "english_name": meta["english_name"],
            "cues": cues,
        }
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

    active_lang = get_active_language_code(request.user, request)
    try:
        refined_md = refine_transcript_document(
            app_name=sess.workspace.name,
            session_name=sess.name,
            sme_name=sess.sme_name or "SME",
            sme_email=sess.sme_email or "",
            duration=sess.duration,
            raw_transcript_md=trans_doc.content,
            frames=frames,
            target_language=active_lang,
        )
        seed_markdown_translation(refined_md, active_lang, kind="transcript")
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

    active_lang = get_active_language_code(request.user, request)
    try:
        questions = generate_workspace_assessment(
            workspace_name=workspace.name,
            workspace_domain=workspace.domain,
            knowledge_sources=knowledge_sources,
            tud_content=tud_text,
            question_count=q_count,
            target_language=active_lang,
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
        if passed:
            course_obj = _ensure_workspace_course(assess.workspace, created_by=request.user)
            _issue_course_certificate_for_attempt(course_obj, request.user, latest_attempt)

    past_attempts = AssessmentAttempt.objects.filter(assessment=assess, user=request.user)[:10]
    if latest_attempt is None and past_attempts:
        latest_attempt = past_attempts[0]

    course_obj = Course.objects.filter(workspace=assess.workspace).first()
    earned_certificate = (
        CourseCertificate.objects.filter(course=course_obj, user=request.user).first()
        if course_obj
        else None
    )

    active_lang = get_active_language_code(request.user, request)
    translated_questions = translate_assessment_questions_cached(full_questions, active_lang)
    display_title = translate_plain_text_cached(assess.title, active_lang, kind="assess_title")
    display_desc = translate_plain_text_cached(assess.description, active_lang, kind="assess_desc")
    display_course_title = (
        translate_plain_text_cached(course_obj.title, active_lang, kind="course_title")
        if course_obj
        else ""
    )

    return render(
        request,
        "core/assessment_take.html",
        {
            "assessment": assess,
            "display_assessment_title": display_title,
            "display_assessment_desc": display_desc,
            "workspace": assess.workspace,
            "course": course_obj,
            "display_course_title": display_course_title,
            "earned_certificate": earned_certificate,
            "questions": _strip_answer_keys(translated_questions),
            "latest_attempt": latest_attempt,
            "past_attempts": past_attempts,
        },
    )


def _format_answer_key_markdown(assess: Assessment, questions_override: list = None, title_override: str = "") -> str:
    q_list = questions_override if questions_override is not None else (assess.questions_json or [])
    head_title = title_override or assess.title
    lines = [
        f"# Official SME Answer Key: {head_title}\n",
        f"**Workspace:** {assess.workspace.name}  ",
        f"**Pass Threshold:** {assess.pass_percentage}% Required  ",
        f"**Total Questions:** {len(q_list)}  \n---\n",
    ]
    for idx, q in enumerate(q_list, start=1):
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
    active_lang = get_active_language_code(request.user, request)
    t_questions = translate_assessment_questions_cached(assess.questions_json or [], active_lang)
    enriched_questions = []
    for idx, q in enumerate(t_questions, start=1):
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
    active_lang = get_active_language_code(request.user, request)
    t_qs = translate_assessment_questions_cached(assess.questions_json or [], active_lang)
    t_title = translate_plain_text_cached(assess.title, active_lang, kind="assess_title")
    md = _format_answer_key_markdown(assess, questions_override=t_qs, title_override=t_title)
    safe_ws = re.sub(r"[^a-zA-Z0-9_-]", "_", assess.workspace.name)
    fname = f"{safe_ws}_SME_Answer_Key_A{assess.id}"

    f_lower = fmt.lower()
    if f_lower == "md":
        resp = HttpResponse(md, content_type="text/markdown; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{fname}.md"'
        return resp
    if f_lower == "docx":
        buf = markdown_to_docx(t_title, md, assess.workspace.name, "SME_ANSWER_KEY", 1)
        return FileResponse(buf, as_attachment=True, filename=f"{fname}.docx")
    if f_lower == "pdf":
        buf = markdown_to_pdf(t_title, md, assess.workspace.name, "SME_ANSWER_KEY", 1)
        return FileResponse(buf, as_attachment=True, filename=f"{fname}.pdf")
    raise Http404("Unsupported export format")


@require_POST
@require_permission("can_manage_assessments")
def delete_assessment_view(request, assessment_id: int):
    assess = get_object_or_404(Assessment, id=assessment_id)
    ws_id = assess.workspace_id
    assess.delete()
    return redirect(f"/workspaces/{ws_id}/?tab=assessments")


# ==================== LEARNER COURSE PORTAL, SNAPSHOTS, TRACKING & CERTIFICATES ==================== #


def _ensure_workspace_course(workspace: Workspace, created_by=None) -> Course:
    """Create initial frozen Course snapshot for a workspace without overwriting later workspace changes silently."""
    course = Course.objects.filter(workspace=workspace).first()
    if course:
        if not course.snapshot_updated_at and not course.curriculum_snapshot:
            return build_and_freeze_course_snapshot(
                course, updated_by=created_by, use_ai_study_assets=False
            )
        return course

    desc = (
        workspace.description.strip()
        if workspace.description and workspace.description.strip()
        else f"Complete guided course for {workspace.name} covering video lessons, bite clips, visual gallery, audio overview, flashcards, SOPs, TUD book, and certification exam."
    )
    course = Course.objects.create(
        workspace=workspace,
        title=f"{workspace.name} — Mastery Course",
        description=desc,
        domain=workspace.domain or "General Enterprise",
        estimated_minutes=30,
        is_published=True,
        created_by=created_by or workspace.created_by,
    )
    return build_and_freeze_course_snapshot(
        course, updated_by=created_by or workspace.created_by, use_ai_study_assets=False
    )


def _auto_sync_workspace_courses(user=None):
    """Ensure every populated workspace has an initial Course snapshot (never mutates existing courses silently)."""
    existing_ws_ids = set(Course.objects.values_list("workspace_id", flat=True))
    for ws in Workspace.objects.exclude(id__in=existing_ws_ids):
        if ws.sessions.exists() or ws.documents.exists() or ws.assessments.exists():
            _ensure_workspace_course(ws, created_by=user)
    for empty_c in Course.objects.filter(snapshot_updated_at__isnull=True, curriculum_snapshot=[]):
        build_and_freeze_course_snapshot(empty_c, updated_by=user, use_ai_study_assets=False)


def _issue_course_certificate_for_attempt(
    course: Course, user, attempt: AssessmentAttempt
) -> CourseCertificate:
    """Unlock or upgrade a persisted completion certificate and mark mandatory assignments complete."""
    cert = CourseCertificate.objects.filter(course=course, user=user).first()
    if cert:
        if attempt.score_percent >= cert.score_percent:
            cert.score_percent = attempt.score_percent
            cert.assessment_attempt = attempt
            cert.save(update_fields=["score_percent", "assessment_attempt"])
    else:
        code = f"LTSS-{timezone.now().year}-{uuid.uuid4().hex[:8].upper()}"
        cert = CourseCertificate.objects.create(
            certificate_code=code,
            course=course,
            user=user,
            assessment_attempt=attempt,
            score_percent=attempt.score_percent,
        )

    prog, _ = CourseProgress.objects.get_or_create(course=course, user=user)
    done_list = list(prog.completed_steps or [])
    step_key = f"assess_{attempt.assessment_id}"
    if step_key not in done_list:
        done_list.append(step_key)
        prog.completed_steps = done_list
        prog.current_step = step_key
        prog.save(update_fields=["completed_steps", "current_step", "updated_at"])

    CourseAssignment.objects.filter(
        course=course, assignee=user, completed_at__isnull=True
    ).update(completed_at=timezone.now())
    return cert


def _build_assignment_status(assignment: CourseAssignment, progress_pct: int, cert) -> dict:
    """Compute human-friendly status and due countdown for mandatory/assigned courses."""
    now = timezone.now()
    if cert or assignment.completed_at:
        return {
            "state": "completed",
            "label": "Completed",
            "badge_class": "bg-success text-white",
            "is_overdue": False,
        }
    if now > assignment.due_at:
        delta = now - assignment.due_at
        overdue_days = max(1, delta.days) if delta.days > 0 else 0
        due_txt = f"Overdue ({overdue_days}d)" if overdue_days else "Overdue"
        return {
            "state": "overdue",
            "label": due_txt,
            "badge_class": "bg-danger text-white",
            "is_overdue": True,
        }
    days_left = max(0, (assignment.due_at - now).days)
    if progress_pct > 0:
        return {
            "state": "in_progress",
            "label": f"In Progress • {days_left}d left",
            "badge_class": "bg-warning text-dark",
            "is_overdue": False,
        }
    return {
        "state": "pending",
        "label": f"Assigned • Due in {days_left}d",
        "badge_class": "bg-primary text-white",
        "is_overdue": False,
    }


@login_required
def courses_catalog_view(request):
    _auto_sync_workspace_courses(request.user)
    perms = get_user_permissions(request.user)
    q = (request.GET.get("q") or "").strip()
    domain_filter = (request.GET.get("domain") or "").strip()
    status_filter = (request.GET.get("filter") or "all").strip()

    qs = Course.objects.select_related("workspace", "snapshot_updated_by").all()
    if not perms.get("can_publish_course"):
        qs = qs.filter(is_published=True)

    all_domains = sorted({c.domain for c in qs if c.domain})

    if q:
        qs = qs.filter(
            Q(title__icontains=q)
            | Q(description__icontains=q)
            | Q(domain__icontains=q)
            | Q(workspace__name__icontains=q)
        )
    if domain_filter:
        qs = qs.filter(domain=domain_filter)

    progress_map = {
        p.course_id: p
        for p in CourseProgress.objects.filter(user=request.user)
    }
    cert_map = {
        c.course_id: c
        for c in CourseCertificate.objects.filter(user=request.user)
    }
    assignment_map = {
        a.course_id: a
        for a in CourseAssignment.objects.filter(assignee=request.user).select_related("assigned_by")
    }

    active_lang = get_active_language_code(request.user, request)
    qs_list = list(qs)
    cards_meta_map = batch_translate_course_cards(qs_list, active_lang, cache_only=True)
    catalog_needs_hydration = any(
        needs_translation_api(
            json.dumps([c.title or "", c.description or "", c.domain or ""], ensure_ascii=False),
            active_lang,
            prefix="batch:course_meta",
        )
        for c in qs_list
    )

    mandatory_summary = {"total": 0, "completed": 0, "overdue": 0, "pending": 0}
    course_cards = []
    for course in qs_list:
        modules, stats = hydrate_frozen_course_modules(course, user=request.user)
        c_meta = cards_meta_map.get(
            course.id,
            {"title": course.title, "description": course.description, "domain": course.domain},
        )
        prog = progress_map.get(course.id)
        done_set = set(prog.completed_steps or []) if prog else set()
        for m in modules:
            if m.get("passed"):
                done_set.add(m["step_key"])
        total_steps = len(modules)
        done_count = sum(1 for m in modules if m["step_key"] in done_set)
        pct = int(round((done_count / total_steps) * 100)) if total_steps > 0 else 0

        cert = cert_map.get(course.id)
        assignment = assignment_map.get(course.id)
        assign_status = (
            _build_assignment_status(assignment, pct, cert) if assignment else None
        )
        if assignment and assignment.is_mandatory:
            mandatory_summary["total"] += 1
            if assign_status["state"] == "completed":
                mandatory_summary["completed"] += 1
            elif assign_status["is_overdue"]:
                mandatory_summary["overdue"] += 1
            else:
                mandatory_summary["pending"] += 1

        if status_filter == "certified" and not cert:
            continue
        if status_filter == "in_progress" and (pct == 0 or cert):
            continue
        if status_filter == "mandatory" and not (assignment and assignment.is_mandatory):
            continue

        pending_updates = (
            get_course_pending_updates(course)
            if perms.get("can_publish_course")
            else {"has_updates": False, "changes": [], "summary": ""}
        )

        course_cards.append(
            {
                "course": course,
                "display_title": c_meta["title"],
                "display_description": c_meta["description"],
                "display_domain": c_meta["domain"],
                "stats": stats,
                "total_steps": total_steps,
                "completed_steps": done_count,
                "progress_percent": pct,
                "certificate": cert,
                "assignment": assignment,
                "assign_status": assign_status,
                "pending_updates": pending_updates,
            }
        )

    course_cards.sort(
        key=lambda row: (
            0 if (row["assign_status"] and row["assign_status"]["is_overdue"]) else (
                1 if (row["assignment"] and row["assignment"].is_mandatory and row["assign_status"]["state"] != "completed") else 2
            ),
            -row["course"].id,
        )
    )

    assignable_users = (
        User.objects.filter(is_active=True).select_related("profile").order_by("first_name", "username")
        if perms.get("can_assign_courses")
        else []
    )

    return render(
        request,
        "core/courses_catalog.html",
        {
            "course_cards": course_cards,
            "query": q,
            "domain_filter": domain_filter,
            "status_filter": status_filter,
            "all_domains": all_domains,
            "total_certificates": len(cert_map),
            "mandatory_summary": mandatory_summary,
            "assignable_users": assignable_users,
            "needs_live_hydration": catalog_needs_hydration,
        },
    )


@require_POST
@require_permission("can_publish_course")
def sync_workspace_course_view(request, workspace_id: int):
    workspace = get_object_or_404(Workspace, id=workspace_id)
    existed = Course.objects.filter(workspace=workspace).exists()
    course = _ensure_workspace_course(workspace, created_by=request.user)
    title = (request.POST.get("title") or "").strip()
    description = (request.POST.get("description") or "").strip()
    domain = (request.POST.get("domain") or "").strip()
    if title:
        course.title = title
    if description:
        course.description = description
    if domain:
        course.domain = domain
    if "is_published" in request.POST:
        course.is_published = request.POST.get("is_published") == "true"
    course.save()

    push_latest = (request.POST.get("push_latest") or "").lower() in ("1", "true", "yes", "on")
    if push_latest or not existed:
        active_lang = get_active_language_code(request.user, request)
        build_and_freeze_course_snapshot(course, updated_by=request.user, target_language=active_lang)

    next_url = request.POST.get("next") or f"/courses/{course.id}/"
    return redirect(next_url if next_url.startswith("/") else f"/courses/{course.id}/")


@require_POST
@require_permission("can_publish_course")
def publish_latest_course_data_view(request, course_id: int):
    course = get_object_or_404(Course.objects.select_related("workspace"), id=course_id)
    active_lang = get_active_language_code(request.user, request)
    build_and_freeze_course_snapshot(course, updated_by=request.user, target_language=active_lang)
    next_url = request.POST.get("next") or f"/courses/{course.id}/"
    return redirect(next_url if next_url.startswith("/") else f"/courses/{course.id}/")


@require_POST
@require_permission("can_assign_courses")
def assign_course_view(request, course_id: int):
    course = get_object_or_404(Course, id=course_id)
    raw_ids = [int(x) for x in request.POST.getlist("assignee_ids") if str(x).isdigit()]
    is_mandatory = (request.POST.get("is_mandatory") or "true").lower() in ("1", "true", "yes", "on")
    notes = (request.POST.get("notes") or "").strip()
    due_raw = (request.POST.get("due_at") or "").strip()

    due_at = timezone.now() + datetime.timedelta(days=7)
    if due_raw:
        for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d"):
            try:
                parsed = datetime.datetime.strptime(due_raw, fmt)
                if fmt == "%Y-%m-%d":
                    parsed = parsed.replace(hour=23, minute=59)
                due_at = timezone.make_aware(parsed, timezone.get_current_timezone()) if timezone.is_naive(parsed) else parsed
                break
            except ValueError:
                continue

    if raw_ids:
        users = User.objects.filter(id__in=raw_ids, is_active=True)
        for u in users:
            cert = CourseCertificate.objects.filter(course=course, user=u).first()
            CourseAssignment.objects.update_or_create(
                course=course,
                assignee=u,
                defaults={
                    "assigned_by": request.user,
                    "due_at": due_at,
                    "is_mandatory": is_mandatory,
                    "notes": notes,
                    "completed_at": cert.issued_at if cert else None,
                },
            )

    next_url = request.POST.get("next") or "/courses/tracking/"
    return redirect(next_url if next_url.startswith("/") else "/courses/tracking/")


@require_permission("can_track_courses")
def course_tracking_view(request):
    _auto_sync_workspace_courses(request.user)
    course_filter = (request.GET.get("course_id") or "").strip()
    status_filter = (request.GET.get("status") or "all").strip()
    mandatory_only = request.GET.get("mandatory") == "1"

    qs = CourseAssignment.objects.select_related(
        "course", "course__workspace", "assignee", "assignee__profile", "assigned_by"
    ).all()
    if course_filter.isdigit():
        qs = qs.filter(course_id=int(course_filter))
    if mandatory_only:
        qs = qs.filter(is_mandatory=True)

    prog_map = {
        (p.course_id, p.user_id): p
        for p in CourseProgress.objects.all()
    }
    cert_map = {
        (c.course_id, c.user_id): c
        for c in CourseCertificate.objects.all()
    }
    course_modules_cache = {}
    for c in Course.objects.select_related("workspace").all():
        mods, _ = hydrate_frozen_course_modules(c)
        course_modules_cache[c.id] = [m["step_key"] for m in mods]

    rows = []
    kpis = {"total": 0, "mandatory": 0, "completed": 0, "overdue": 0, "in_progress": 0}
    for assign in qs:
        step_keys = course_modules_cache.get(assign.course_id, [])
        prog = prog_map.get((assign.course_id, assign.assignee_id))
        done_set = set(prog.completed_steps or []) if prog else set()
        total_steps = len(step_keys)
        done_count = sum(1 for k in step_keys if k in done_set)
        pct = int(round((done_count / total_steps) * 100)) if total_steps > 0 else 0
        cert = cert_map.get((assign.course_id, assign.assignee_id))
        if cert:
            pct = 100

        st = _build_assignment_status(assign, pct, cert)
        kpis["total"] += 1
        if assign.is_mandatory:
            kpis["mandatory"] += 1
        if st["state"] == "completed":
            kpis["completed"] += 1
        elif st["state"] == "overdue":
            kpis["overdue"] += 1
        else:
            kpis["in_progress"] += 1

        if status_filter != "all" and st["state"] != status_filter:
            continue

        rows.append(
            {
                "assignment": assign,
                "status": st,
                "progress_percent": pct,
                "done_count": done_count,
                "total_steps": total_steps,
                "certificate": cert,
            }
        )

    kpis["completion_rate"] = (
        int(round((kpis["completed"] / kpis["total"]) * 100)) if kpis["total"] else 0
    )

    return render(
        request,
        "core/course_tracking.html",
        {
            "rows": rows,
            "kpis": kpis,
            "courses": Course.objects.all().order_by("title"),
            "users": User.objects.filter(is_active=True).select_related("profile").order_by("first_name", "username"),
            "course_filter": course_filter,
            "status_filter": status_filter,
            "mandatory_only": mandatory_only,
        },
    )


@require_POST
@require_permission("can_assign_courses")
def delete_course_assignment_view(request, assignment_id: int):
    assign = get_object_or_404(CourseAssignment, id=assignment_id)
    assign.delete()
    return redirect("/courses/tracking/")


@login_required
def course_player_view(request, course_id: int):
    course = get_object_or_404(Course.objects.select_related("workspace"), id=course_id)
    perms = get_user_permissions(request.user)
    if not course.is_published and not perms.get("can_publish_course"):
        return HttpResponseForbidden("This course has not been published for learners yet.")

    if not course.snapshot_updated_at and not course.curriculum_snapshot:
        build_and_freeze_course_snapshot(course, updated_by=request.user, use_ai_study_assets=False)

    modules, stats = hydrate_frozen_course_modules(course, user=request.user)
    prog, _ = CourseProgress.objects.get_or_create(course=course, user=request.user)
    done_set = set(prog.completed_steps or [])

    cert = CourseCertificate.objects.filter(course=course, user=request.user).first()
    passed_attempt = (
        AssessmentAttempt.objects.filter(
            assessment__workspace=course.workspace, user=request.user, passed=True
        )
        .select_related("assessment")
        .first()
    )
    if passed_attempt and not cert:
        cert = _issue_course_certificate_for_attempt(course, request.user, passed_attempt)

    updated_done = False
    for m in modules:
        if m.get("passed") and m["step_key"] not in done_set:
            done_set.add(m["step_key"])
            updated_done = True
    if updated_done:
        prog.completed_steps = [m["step_key"] for m in modules if m["step_key"] in done_set]
        prog.save(update_fields=["completed_steps", "updated_at"])

    for m in modules:
        m["completed"] = (m["step_key"] in done_set) or any(
            ak in done_set for ak in m.get("alias_keys", [])
        )

    sections = []
    sec_map = {}
    for m in modules:
        sec_title = m.get("section") or "Course Content"
        if sec_title not in sec_map:
            sec_obj = {"title": sec_title, "steps": []}
            sec_map[sec_title] = sec_obj
            sections.append(sec_obj)
        sec_map[sec_title]["steps"].append(m)

    requested_key = (request.GET.get("step") or "").strip()
    requested_tab = (request.GET.get("tab") or "").strip().lower()
    active_idx = 0
    if modules:
        key_to_idx = {}
        for i, m in enumerate(modules):
            key_to_idx[m["step_key"]] = i
            for ak in m.get("alias_keys", []):
                key_to_idx[ak] = i
        if requested_key and requested_key in key_to_idx:
            active_idx = key_to_idx[requested_key]
        elif prog.current_step and prog.current_step in key_to_idx:
            active_idx = key_to_idx[prog.current_step]
        else:
            first_pending = next((i for i, m in enumerate(modules) if not m["completed"]), 0)
            active_idx = first_pending

    active_step = modules[active_idx] if modules else None
    prev_step = modules[active_idx - 1] if modules and active_idx > 0 else None
    next_step = modules[active_idx + 1] if modules and active_idx + 1 < len(modules) else None

    initial_lesson_tab = "video"
    if active_step and active_step.get("kind") == "lesson":
        if requested_tab in ("video", "sop", "transcript", "frames"):
            initial_lesson_tab = requested_tab
        elif requested_key.endswith("_sop"):
            initial_lesson_tab = "sop"
        elif requested_key.endswith("_transcript"):
            initial_lesson_tab = "transcript"
        elif not active_step.get("media_id") and not active_step.get("source_url"):
            initial_lesson_tab = "sop" if active_step.get("sop_content_snapshot") else "transcript"

    completed_count = sum(1 for m in modules if m["completed"])
    progress_pct = int(round((completed_count / len(modules)) * 100)) if modules else 0

    user_assignment = CourseAssignment.objects.filter(
        course=course, assignee=request.user
    ).first()
    assign_status = (
        _build_assignment_status(user_assignment, progress_pct, cert)
        if user_assignment
        else None
    )
    pending_updates = (
        get_course_pending_updates(course)
        if perms.get("can_publish_course")
        else {"has_updates": False, "changes": [], "summary": ""}
    )
    assignable_users = (
        User.objects.filter(is_active=True).select_related("profile").order_by("first_name", "username")
        if perms.get("can_assign_courses")
        else []
    )

    # Filter out boilerplate TOC/Purpose/Overview cards AND clean curated technical visuals
    from core.services.course_builder import (
        _extract_fallback_flashcards_and_audio,
        get_curated_visual_gallery,
        is_valid_flashcard,
    )

    raw_cards = [
        c for c in (course.flashcards_json or [])
        if is_valid_flashcard(c)
    ]
    if (not raw_cards or len(raw_cards) < len(course.flashcards_json or [])) and course.workspace:
        fresh_cards, _ = _extract_fallback_flashcards_and_audio(
            course.workspace,
            course.title,
            list(course.workspace.sessions.all()),
            course.workspace.documents.filter(doc_type__in=["TUD", "SUD"], session__isnull=True).first(),
        )
        # Keep existing valid cards plus fresh conceptual cards without exceeding 12
        seen_f = {c["front"].lower() for c in raw_cards}
        for fc in fresh_cards:
            if fc["front"].lower() not in seen_f and len(raw_cards) < 12:
                seen_f.add(fc["front"].lower())
                raw_cards.append(fc)

    curated_gallery = get_curated_visual_gallery(course)

    core_modules = [
        m for m in modules
        if m.get("kind") not in ("audio_overview", "images_gallery", "flashcards")
    ]
    studio_modules = [
        m for m in modules
        if m.get("kind") in ("audio_overview", "images_gallery", "flashcards")
    ]
    core_sections = []
    sec_map = {}
    for idx_c, m in enumerate(core_modules, start=1):
        m["core_index"] = idx_c
        sec_title = m.get("section") or "Course Curriculum"
        if sec_title not in sec_map:
            s_obj = {"title": sec_title, "steps": []}
            sec_map[sec_title] = s_obj
            core_sections.append(s_obj)
        sec_map[sec_title]["steps"].append(m)

    core_completed = sum(1 for m in core_modules if m["completed"])
    progress_pct = int(round((core_completed / len(core_modules)) * 100)) if core_modules else progress_pct

    studio_links = {
        "first_lesson": next((m["step_key"] for m in modules if m.get("kind") in ("lesson", "video")), None),
        "tud": next((m["step_key"] for m in modules if m.get("kind") == "tud"), None),
        "audio": next((m["step_key"] for m in modules if m.get("kind") == "audio_overview"), None),
        "gallery": next((m["step_key"] for m in modules if m.get("kind") == "images_gallery"), None) if curated_gallery else None,
        "flashcards": next((m["step_key"] for m in modules if m.get("kind") == "flashcards"), None),
        "exam": next((m["step_key"] for m in modules if m.get("kind") == "assessment"), None),
    }

    active_lang = get_active_language_code(request.user, request)
    c_meta = translate_course_metadata_cached(
        course.title, course.description, course.domain, active_lang, cache_only=True
    )
    # Fast cache-only lookup (<5ms!) so course loads & step progression never block synchronously
    all_labels = [course.title, course.domain]
    for sec in core_sections:
        all_labels.append(sec["title"])
        for st in sec["steps"]:
            all_labels.append(st["title"])
    for st in studio_modules:
        all_labels.append(st["title"])
    if active_step:
        if active_step.get("title"):
            all_labels.append(active_step["title"])
        if active_step.get("subtitle"):
            all_labels.append(active_step["subtitle"])
        if active_step.get("assessment_description"):
            all_labels.append(active_step["assessment_description"])
        for clip in active_step.get("bit_clips") or []:
            if clip.get("title"):
                all_labels.append(clip["title"])

    labels_map = batch_translate_labels_cached(
        all_labels, active_lang, kind="course_labels", cache_only=True
    )

    localized_cards = (
        translate_flashcards_cached(raw_cards, active_lang, cache_only=True)
        if raw_cards
        else []
    )
    localized_audio = (
        translate_audio_overview_cached(course.audio_overview_script or {}, active_lang, cache_only=True)
        if course.audio_overview_script
        else {}
    )

    needs_hydration = False
    if active_step:
        active_step = dict(active_step)
        if active_step.get("sop_content_snapshot"):
            if needs_translation_api(active_step["sop_content_snapshot"], active_lang, prefix="md:sop"):
                needs_hydration = True
            active_step["sop_content_snapshot"] = translate_markdown_cached(
                active_step["sop_content_snapshot"], active_lang, kind="sop", cache_only=True
            )
        if active_step.get("transcript_content_snapshot"):
            if needs_translation_api(active_step["transcript_content_snapshot"], active_lang, prefix="md:transcript"):
                needs_hydration = True
            active_step["transcript_content_snapshot"] = translate_markdown_cached(
                active_step["transcript_content_snapshot"], active_lang, kind="transcript", cache_only=True
            )
        if active_step.get("content_snapshot"):
            if needs_translation_api(active_step["content_snapshot"], active_lang, prefix="md:tud"):
                needs_hydration = True
            active_step["content_snapshot"] = translate_markdown_cached(
                active_step["content_snapshot"], active_lang, kind="tud", cache_only=True
            )
        if active_step.get("assessment_description"):
            active_step["assessment_description"] = labels_map.get(
                active_step["assessment_description"], active_step["assessment_description"]
            )
        if active_step.get("title"):
            active_step["title"] = labels_map.get(active_step["title"], active_step["title"])
        if active_step.get("subtitle"):
            active_step["subtitle"] = labels_map.get(active_step["subtitle"], active_step["subtitle"])
        if active_step.get("bit_clips"):
            t_clips = []
            for clip in active_step["bit_clips"]:
                nc = dict(clip)
                nc["title"] = labels_map.get(clip.get("title", ""), clip.get("title", ""))
                t_clips.append(nc)
            active_step["bit_clips"] = t_clips

        kind_now = active_step.get("kind")
        if kind_now == "flashcards" and raw_cards and localized_cards == raw_cards and active_lang != "en":
            if needs_translation_api(json.dumps(raw_cards, ensure_ascii=False), active_lang, prefix="flashcards"):
                needs_hydration = True
        if kind_now == "audio_overview" and course.audio_overview_script and active_lang != "en":
            if needs_translation_api(json.dumps(course.audio_overview_script, ensure_ascii=False), active_lang, prefix="audio_overview"):
                needs_hydration = True

    for lbl in all_labels[:8]:
        if needs_translation_api(lbl, active_lang, prefix="txt:course_labels"):
            needs_hydration = True
            break

    for sec in core_sections:
        sec["title"] = labels_map.get(sec["title"], sec["title"])
        for st in sec["steps"]:
            st["title"] = labels_map.get(st["title"], st["title"])
    for st in studio_modules:
        st["title"] = labels_map.get(st["title"], st["title"])

    # Warm remaining steps quietly in background whenever non-English language is active
    if active_lang != "en":
        prewarm_course_translations_async(
            course.id, active_lang, priority_step_key=active_step["step_key"] if active_step else ""
        )

    return render(
        request,
        "core/course_player.html",
        {
            "course": course,
            "display_course_title": c_meta["title"],
            "display_course_domain": c_meta["domain"],
            "workspace": course.workspace,
            "modules": modules,
            "core_modules": core_modules,
            "studio_modules": studio_modules,
            "core_sections": core_sections,
            "sections": sections,
            "stats": stats,
            "active_step": active_step,
            "prev_step": prev_step,
            "next_step": next_step,
            "initial_lesson_tab": initial_lesson_tab,
            "studio_links": studio_links,
            "completed_count": core_completed if core_modules else completed_count,
            "total_core_count": len(core_modules) if core_modules else len(modules),
            "progress_percent": progress_pct,
            "certificate": cert,
            "flashcards": localized_cards,
            "audio_overview": localized_audio,
            "visual_gallery": curated_gallery,
            "pending_updates": pending_updates,
            "user_assignment": user_assignment,
            "assign_status": assign_status,
            "assignable_users": assignable_users,
            "needs_live_hydration": needs_hydration,
        },
    )


@require_POST
@login_required
def complete_course_step_view(request, course_id: int):
    course = get_object_or_404(Course.objects.select_related("workspace"), id=course_id)
    modules, _ = hydrate_frozen_course_modules(course, user=request.user)
    valid_keys = [m["step_key"] for m in modules]
    alias_to_canonical = {}
    for m in modules:
        alias_to_canonical[m["step_key"]] = m["step_key"]
        for ak in m.get("alias_keys", []):
            alias_to_canonical[ak] = m["step_key"]

    step_key = alias_to_canonical.get((request.POST.get("step_key") or "").strip(), "")
    next_key = alias_to_canonical.get((request.POST.get("next_step") or "").strip(), "")

    prog, _ = CourseProgress.objects.get_or_create(course=course, user=request.user)
    done_list = list(prog.completed_steps or [])
    if step_key and step_key in valid_keys and step_key not in done_list:
        done_list.append(step_key)

    target_key = next_key if next_key in valid_keys else ""
    if not target_key and step_key in valid_keys:
        idx = valid_keys.index(step_key)
        if idx + 1 < len(valid_keys):
            target_key = valid_keys[idx + 1]
        else:
            target_key = step_key

    prog.completed_steps = done_list
    prog.current_step = target_key or prog.current_step
    prog.save(update_fields=["completed_steps", "current_step", "updated_at"])

    active_lang = get_active_language_code(request.user, request)
    if active_lang != "en" and target_key:
        prewarm_course_translations_async(course.id, active_lang, priority_step_key=target_key)

    if target_key:
        return redirect(f"/courses/{course.id}/?step={quote(target_key)}")
    return redirect(f"/courses/{course.id}/")


@login_required
def course_certificate_view(request, course_id: int):
    course = get_object_or_404(Course.objects.select_related("workspace"), id=course_id)
    cert = CourseCertificate.objects.filter(course=course, user=request.user).first()
    if not cert:
        passed_attempt = (
            AssessmentAttempt.objects.filter(
                assessment__workspace=course.workspace, user=request.user, passed=True
            )
            .select_related("assessment")
            .first()
        )
        if passed_attempt:
            cert = _issue_course_certificate_for_attempt(
                course, request.user, passed_attempt
            )

    modules, stats = hydrate_frozen_course_modules(course, user=request.user)
    learner_name = (
        request.user.get_full_name().strip() or request.user.first_name.strip() or request.user.username
    )
    pass_pct = (
        cert.assessment_attempt.assessment.pass_percentage
        if cert and cert.assessment_attempt
        else 90
    )

    active_lang = get_active_language_code(request.user, request)
    c_meta = translate_course_metadata_cached(
        course.title, course.description, course.domain, active_lang
    )

    return render(
        request,
        "core/course_certificate.html",
        {
            "course": course,
            "display_course_title": c_meta["title"],
            "display_course_domain": c_meta["domain"],
            "workspace": course.workspace,
            "certificate": cert,
            "learner_name": learner_name,
            "pass_percentage": pass_pct,
            "stats": stats,
            "first_assessment": course.workspace.assessments.first(),
        },
    )


@login_required
def export_course_certificate_pdf(request, course_id: int):
    course = get_object_or_404(Course.objects.select_related("workspace"), id=course_id)
    cert = CourseCertificate.objects.filter(course=course, user=request.user).first()
    if not cert:
        passed_attempt = (
            AssessmentAttempt.objects.filter(
                assessment__workspace=course.workspace, user=request.user, passed=True
            )
            .select_related("assessment")
            .first()
        )
        if passed_attempt:
            cert = _issue_course_certificate_for_attempt(
                course, request.user, passed_attempt
            )
        else:
            return HttpResponseForbidden(
                "Pass the course assessment (90% minimum) to unlock and download your completion certificate."
            )

    _, stats = hydrate_frozen_course_modules(course, user=request.user)
    learner_name = (
        request.user.get_full_name().strip() or request.user.first_name.strip() or request.user.username
    )
    pass_pct = (
        cert.assessment_attempt.assessment.pass_percentage
        if cert.assessment_attempt
        else 90
    )
    active_lang = get_active_language_code(request.user, request)
    c_meta = translate_course_metadata_cached(
        course.title, course.description, course.domain, active_lang
    )
    ui_strs = get_ui_strings(active_lang)
    summary = (
        f"Curriculum Completed: {stats['videos']} Video(s), {stats['transcripts']} Transcript(s), "
        f"{stats['sops']} Technical SOP(s), {stats['tud']} TUD Book & Certification Assessment"
    )
    localized_summary = translate_plain_text_cached(summary, active_lang, kind="cert_summary")
    cert_intro = translate_plain_text_cached("This certifies that", active_lang, kind="cert_intro")
    cert_body = translate_plain_text_cached(
        "has successfully completed all instructional video sessions, transcripts, Technical SOPs, TUD architecture guides, and passed the certification assessment for",
        active_lang,
        kind="cert_body",
    )
    buf = generate_certificate_pdf(
        learner_name=learner_name,
        course_title=c_meta["title"],
        domain=c_meta["domain"],
        certificate_code=cert.certificate_code,
        score_percent=cert.score_percent,
        pass_percentage=pass_pct,
        issued_date_str=cert.issued_at.strftime("%B %d, %Y"),
        modules_summary=localized_summary,
        cert_heading=ui_strs.get("certificate_title", "Certificate of Completion"),
        cert_intro=cert_intro,
        cert_body=cert_body,
    )
    safe_title = re.sub(r"[^a-zA-Z0-9_-]", "_", course.workspace.name)
    return FileResponse(
        buf,
        as_attachment=True,
        filename=f"{safe_title}_Certificate_{cert.certificate_code}.pdf",
        content_type="application/pdf",
    )


# ==================== ASYNC LIVE TRANSLATION HYDRATION APIS ==================== #


@require_POST
@login_required
def hydrate_course_i18n_api(request, course_id: int):
    """Translate active course step + visible labels using pure-HTTP threads + main-thread SQLite save."""
    from concurrent.futures import ThreadPoolExecutor
    from core.services.i18n_service import (
        _cache_set,
        _hash_payload,
        translate_markdown_network_only,
        translate_string_batch_network_only,
    )

    course = get_object_or_404(Course.objects.select_related("workspace"), id=course_id)
    active_lang = get_active_language_code(request.user, request)
    step_key = (request.GET.get("step") or request.POST.get("step") or "").strip()

    modules, _ = hydrate_frozen_course_modules(course, user=request.user)
    active_step = next((m for m in modules if m["step_key"] == step_key), modules[0] if modules else None)

    all_labels = [course.title, course.domain]
    for m in modules:
        all_labels.append(m.get("section") or "")
        all_labels.append(m.get("title") or "")
        for clip in m.get("bit_clips") or []:
            all_labels.append(clip.get("title") or "")
    if active_step:
        all_labels.append(active_step.get("subtitle") or "")
        all_labels.append(active_step.get("assessment_description") or "")

    # Step 1 (main thread): Read cache cleanly on SQLite request thread
    meta_vals = [course.title or "", course.description or "", course.domain or ""]
    meta = translate_course_metadata_cached(*meta_vals, active_lang, cache_only=True)
    need_meta = needs_translation_api(
        json.dumps(meta_vals, ensure_ascii=False), active_lang, prefix="batch:course_meta"
    )

    lbls = batch_translate_labels_cached(all_labels, active_lang, kind="course_labels", cache_only=True)
    missing_lbls = [
        lbl.strip()
        for lbl in dict.fromkeys(all_labels)
        if lbl and lbl.strip() and needs_translation_api(lbl.strip(), active_lang, prefix="txt:course_labels")
    ]

    md_jobs = []
    out = {"success": True, "language": active_lang}
    if active_step:
        for field, out_key, kind in (
            ("sop_content_snapshot", "sop_markdown", "sop"),
            ("transcript_content_snapshot", "transcript_markdown", "transcript"),
            ("content_snapshot", "content_markdown", "tud"),
        ):
            src = active_step.get(field)
            if src:
                cached_or_orig = translate_markdown_cached(src, active_lang, kind=kind, cache_only=True)
                out[out_key] = cached_or_orig
                if needs_translation_api(src, active_lang, prefix=f"md:{kind}"):
                    md_jobs.append((src, out_key, kind, _hash_payload(src, prefix=f"md:{kind}")))

    # Step 2 (worker pool — ZERO DB queries, pure Gemini HTTP): Translate cache misses in parallel
    new_meta = new_lbls = None
    new_mds = []
    if need_meta or missing_lbls or md_jobs:
        with ThreadPoolExecutor(max_workers=4) as pool:
            f_meta = pool.submit(translate_string_batch_network_only, meta_vals, active_lang) if need_meta else None
            f_lbls = pool.submit(translate_string_batch_network_only, missing_lbls, active_lang) if missing_lbls else None
            f_mds = [(ok, k, h, pool.submit(translate_markdown_network_only, src, active_lang)) for src, ok, k, h in md_jobs]
            if f_meta:
                new_meta = f_meta.result()
            if f_lbls:
                new_lbls = f_lbls.result()
            for ok, k, h, fut in f_mds:
                res = fut.result()
                if res:
                    new_mds.append((ok, k, h, res))

    # Step 3 (main thread): Persist cleanly into TranslationCache & build JSON response
    if new_meta and len(new_meta) == 3:
        meta = {"title": new_meta[0], "description": new_meta[1], "domain": new_meta[2]}
        meta_hash = _hash_payload(json.dumps(meta_vals, ensure_ascii=False), prefix="batch:course_meta")
        _cache_set(meta_hash, active_lang, "course_meta", json.dumps(new_meta, ensure_ascii=False))

    if new_lbls and len(new_lbls) == len(missing_lbls):
        for orig, tr in zip(missing_lbls, new_lbls):
            if tr:
                lbls[orig] = tr
                _cache_set(_hash_payload(orig, prefix="txt:course_labels"), active_lang, "course_labels", tr)

    for ok, k, h, res in new_mds:
        out[ok] = res
        _cache_set(h, active_lang, k, res)

    if active_step and active_step.get("kind") == "flashcards" and course.flashcards_json:
        out["flashcards"] = translate_flashcards_cached(course.flashcards_json, active_lang, cache_only=False)
    if active_step and active_step.get("kind") == "audio_overview" and course.audio_overview_script:
        out["audio_overview"] = translate_audio_overview_cached(course.audio_overview_script, active_lang, cache_only=False)

    out["course_title"] = meta["title"]
    out["course_domain"] = meta["domain"]
    out["labels_map"] = lbls
    if active_step:
        out["active_title"] = lbls.get(active_step.get("title", ""), active_step.get("title", ""))
        out["active_subtitle"] = lbls.get(active_step.get("subtitle", ""), active_step.get("subtitle", ""))
        out["clip_titles"] = [
            lbls.get(c.get("title", ""), c.get("title", ""))
            for c in (active_step.get("bit_clips") or [])
        ]

    prewarm_course_translations_async(course.id, active_lang, priority_step_key=step_key)
    return JsonResponse(out)


@require_POST
@login_required
def hydrate_catalog_i18n_api(request):
    """Batch translate all published course cards in one fast call for the catalog view."""
    perms = get_user_permissions(request.user)
    active_lang = get_active_language_code(request.user, request)
    qs = Course.objects.all()
    if not perms.get("can_publish_course"):
        qs = qs.filter(is_published=True)
    meta_map = batch_translate_course_cards(list(qs), active_lang, cache_only=False)
    return JsonResponse({"success": True, "language": active_lang, "courses": meta_map})


@require_POST
@login_required
def hydrate_session_i18n_api(request, session_id: int):
    """Translate session Master Transcript and Technical SOP using pure-HTTP threads + main-thread SQLite save."""
    from concurrent.futures import ThreadPoolExecutor
    from core.services.i18n_service import _cache_set, _hash_payload, translate_markdown_network_only

    sess = get_object_or_404(Session, id=session_id)
    active_lang = get_active_language_code(request.user, request)
    trans_doc = sess.documents.filter(doc_type="TRANSCRIPT").first()
    sop_doc = sess.documents.filter(doc_type="SOP").first()

    out = {"success": True, "language": active_lang}
    jobs = []
    if trans_doc:
        out["transcript_markdown"] = translate_markdown_cached(trans_doc.content, active_lang, "transcript", cache_only=True)
        if needs_translation_api(trans_doc.content, active_lang, prefix="md:transcript"):
            jobs.append((trans_doc.content, "transcript_markdown", "transcript", _hash_payload(trans_doc.content, prefix="md:transcript")))
    if sop_doc:
        out["sop_markdown"] = translate_markdown_cached(sop_doc.content, active_lang, "sop", cache_only=True)
        if needs_translation_api(sop_doc.content, active_lang, prefix="md:sop"):
            jobs.append((sop_doc.content, "sop_markdown", "sop", _hash_payload(sop_doc.content, prefix="md:sop")))

    if jobs:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [(ok, k, h, pool.submit(translate_markdown_network_only, src, active_lang)) for src, ok, k, h in jobs]
            for ok, k, h, f in futs:
                res = f.result()
                if res:
                    out[ok] = res
                    _cache_set(h, active_lang, k, res)
    return JsonResponse(out)


@require_POST
@login_required
def hydrate_workspace_i18n_api(request, workspace_id: int):
    """Translate Workspace TUD markdown asynchronously."""
    workspace = get_object_or_404(Workspace, id=workspace_id)
    active_lang = get_active_language_code(request.user, request)
    tud_doc = workspace.documents.filter(doc_type__in=["TUD", "SUD"], session__isnull=True).order_by("-version", "-id").first()
    out = {"success": True, "language": active_lang}
    if tud_doc:
        out["tud_markdown"] = translate_markdown_cached(tud_doc.content, active_lang, "tud", cache_only=False)
    return JsonResponse(out)
