"""Snapshot builder, micro-learning clips, flashcards, audio overview & pending-update detection."""

import re
from typing import Any, Dict, List, Optional, Tuple

from django.utils import timezone

from app.config import get_setting
from app.services.gemini_service import generate_course_study_assets
from app.services.ingestion_service import format_seconds
from core.models import Course, Document, Session, Workspace


def parse_minutes_from_duration(dur_str: str) -> int:
    """Parse durations like '14:33', '1:02:10', or '25 mins' into rounded minutes."""
    txt = (dur_str or "").strip()
    if ":" in txt:
        parts = [p.strip() for p in txt.split(":") if p.strip().isdigit()]
        if len(parts) == 2:
            return max(1, int(parts[0]) + (1 if int(parts[1]) >= 30 else 0))
        if len(parts) == 3:
            return max(1, int(parts[0]) * 60 + int(parts[1]))
    m = re.search(r"(\d+)", txt)
    if m:
        return max(1, int(m.group(1)))
    return 10


def _build_session_bit_clips(sess: Session) -> List[Dict[str, Any]]:
    """Create bite-sized micro-video jump chapters from a session's transcript segments."""
    segs = list(sess.transcript_segments.all()[:60])
    if not segs:
        return []

    clips: List[Dict[str, Any]] = []
    # Pick evenly spaced chapter points up to 6 micro-clips
    step_interval = max(1, len(segs) // 6)
    selected_indices = list(range(0, len(segs), step_interval))[:6]
    for pos, i in enumerate(selected_indices):
        seg = segs[i]
        next_start = (
            segs[selected_indices[pos + 1]].timestamp_seconds
            if pos + 1 < len(selected_indices)
            else seg.timestamp_seconds + 60.0
        )
        raw_txt = (seg.text or "").strip()
        short_title = re.sub(r"\s+", " ", raw_txt).split(".")[0][:64] or f"Concept Bite {pos + 1}"
        clips.append(
            {
                "clip_idx": pos + 1,
                "start_seconds": int(max(0, seg.timestamp_seconds)),
                "end_seconds": int(max(seg.timestamp_seconds + 15, next_start)),
                "timestamp": seg.timestamp_formatted or format_seconds(seg.timestamp_seconds),
                "speaker": seg.speaker or (sess.sme_name or "SME"),
                "title": short_title,
                "summary": raw_txt[:160],
            }
        )
    return clips


def _extract_fallback_flashcards_and_audio(
    workspace: Workspace,
    course_title: str,
    sessions: List[Session],
    tud_doc: Optional[Document],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Build deterministic flashcards and multi-chapter audio briefing strictly from real workspace artifacts."""
    cards: List[Dict[str, Any]] = []
    chapters: List[Dict[str, Any]] = []

    def _add_card(topic: str, front: str, back: str, hint: str = ""):
        if front and back and len(cards) < 12:
            cards.append(
                {
                    "id": len(cards) + 1,
                    "topic": topic[:60],
                    "front": front.strip()[:260],
                    "back": back.strip()[:520],
                    "hint": hint.strip()[:160],
                }
            )

    def _extract_markdown_sections(md_text: str) -> List[Tuple[str, str]]:
        sections: List[Tuple[str, str]] = []
        current_h = ""
        buf: List[str] = []
        in_code = False
        for line in (md_text or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("```"):
                in_code = not in_code
            if not in_code and stripped.startswith("## "):
                if current_h and buf:
                    sections.append((current_h, "\n".join(buf).strip()))
                current_h = re.sub(r"^#+\s*", "", stripped).strip()
                buf = []
            else:
                buf.append(line)
        if current_h and buf:
            sections.append((current_h, "\n".join(buf).strip()))
        return sections

    chapters.append(
        {
            "timestamp": "00:00",
            "speaker": "Course Host",
            "heading": f"Welcome to {course_title}",
            "text": (
                f"Welcome to the {course_title} learning track for {workspace.domain}. "
                f"This structured course brings together {len(sessions)} recorded session(s), "
                f"step-by-step Standard Operating Procedures, architectural diagrams, flashcards, and certification checks."
            ),
        }
    )

    elapsed_mins = 1
    for sess in sessions:
        sop_doc = sess.documents.filter(doc_type="SOP").first()
        trans_doc = sess.documents.filter(doc_type="TRANSCRIPT").first()
        source_doc = sop_doc or trans_doc
        if not source_doc:
            continue

        sections = _extract_markdown_sections(source_doc.content)
        summary_points = []
        for heading, body in sections[:4]:
            plain = re.sub(r"```[\s\S]*?```", "", body)
            plain = re.sub(r"!\[.*?\]\([^)]+\)", "", plain)
            plain = re.sub(r"[#>*`\[\]]", "", plain)
            plain = re.sub(r"\s+", " ", plain).strip()
            if plain:
                summary_points.append(f"{heading}: {plain[:220]}")
                _add_card(
                    topic=sess.name[:40],
                    front=f"In '{sess.name}', what are the key operational points for: {heading}?",
                    back=plain[:360],
                    hint=f"Review SOP/Transcript section: {heading}",
                )

        # Also extract CLI / verification code blocks for command recall cards
        code_matches = re.findall(r"```(?:bash|sh|yaml|json|sql|python)?\n([\s\S]*?)```", source_doc.content)
        for cm in code_matches[:2]:
            clean_cmd = cm.strip()
            if clean_cmd and not clean_cmd.startswith("flowchart") and not clean_cmd.startswith("graph"):
                first_line = clean_cmd.splitlines()[0].strip()
                _add_card(
                    topic="Operational Command",
                    front=f"Which verified command or snippet is used in '{sess.name}'?",
                    back=clean_cmd[:320],
                    hint=f"Starts with: {first_line[:60]}",
                )

        if summary_points:
            chapters.append(
                {
                    "timestamp": f"{elapsed_mins:02d}:00",
                    "speaker": sess.sme_name or "Engineering SME",
                    "heading": f"Session Walkthrough: {sess.name}",
                    "text": " ".join(summary_points[:2]),
                }
            )
            elapsed_mins += 2

    if tud_doc:
        tud_sections = _extract_markdown_sections(tud_doc.content)
        tud_takeaways = []
        for heading, body in tud_sections[:4]:
            plain = re.sub(r"```[\s\S]*?```", "", body)
            plain = re.sub(r"!\[.*?\]\([^)]+\)", "", plain)
            plain = re.sub(r"[#>*`\[\]]", "", plain)
            plain = re.sub(r"\s+", " ", plain).strip()
            if plain:
                tud_takeaways.append(f"{heading}: {plain[:220]}")
                _add_card(
                    topic="Architecture TUD",
                    front=f"Architecture Concept — Explain '{heading}' in {workspace.name}",
                    back=plain[:360],
                    hint="Covered in the Consolidated Technical Understanding Document (TUD)",
                )
        chapters.append(
            {
                "timestamp": f"{elapsed_mins:02d}:00",
                "speaker": "Principal Architect",
                "heading": "Consolidated Architecture & TUD Deep Dive",
                "text": " ".join(tud_takeaways[:2])
                if tud_takeaways
                else f"Review the consolidated TUD book for {workspace.name} architecture flows, edge cases, and recovery runbooks.",
            }
        )
        elapsed_mins += 1

    chapters.append(
        {
            "timestamp": f"{elapsed_mins:02d}:00",
            "speaker": "Course Host",
            "heading": "Flashcards & Certification Readiness",
            "text": (
                f"After finishing the videos and reading the SOPs and TUD book, practice all {max(1, len(cards))} flashcards "
                "and complete the final certification assessment with a score of 90% or higher to earn your PDF credential."
            ),
        }
    )

    if not cards:
        _add_card(
            topic=workspace.domain or "Architecture",
            front=f"What is the primary purpose of {workspace.name}?",
            back=workspace.description or f"{workspace.name} technical workflows, SOPs, and architecture documentation.",
            hint="Course overview",
        )

    return cards, {
        "title": f"{course_title} — Audio Briefing",
        "summary": f"Guided {len(chapters)}-chapter spoken walkthrough of {workspace.name} videos, SOPs, and TUD architecture.",
        "chapters": chapters,
    }


def _collect_knowledge_text_for_course(
    workspace: Workspace,
    sessions: List[Session],
    tud_doc: Optional[Document],
) -> str:
    parts = [f"WORKSPACE: {workspace.name} ({workspace.domain})\n{workspace.description}"]
    for s in sessions:
        sop = s.documents.filter(doc_type="SOP").first()
        trans = s.documents.filter(doc_type="TRANSCRIPT").first()
        if sop:
            parts.append(f"\n=== SOP: {s.name} (v{sop.version}) ===\n{sop.content[:9000]}")
        elif trans:
            parts.append(f"\n=== TRANSCRIPT: {s.name} (v{trans.version}) ===\n{trans.content[:7000]}")
    if tud_doc:
        parts.append(f"\n=== WORKSPACE TUD BOOK (v{tud_doc.version}) ===\n{tud_doc.content[:14000]}")
    return "\n".join(parts)


def build_and_freeze_course_snapshot(
    course: Course,
    updated_by=None,
    use_ai_study_assets: bool = True,
) -> Course:
    """Capture an immutable Course snapshot (modules, frozen docs, bit-videos, images, flashcards, audio overview)."""
    workspace = course.workspace
    sessions = list(
        workspace.sessions.prefetch_related(
            "documents", "media_assets", "transcript_segments"
        ).order_by("created_at", "id")
    )
    tud_doc = (
        workspace.documents.filter(doc_type__in=["TUD", "SUD"], session__isnull=True)
        .order_by("-version", "-id")
        .first()
    )
    assessments = list(workspace.assessments.order_by("created_at", "id"))

    # Generate Flashcards + Audio Overview via Gemini when available, with deterministic grounded fallback
    flashcards: List[Dict[str, Any]] = []
    audio_overview: Dict[str, Any] = {}
    has_api_key = bool((get_setting("gemini_api_key", "") or "").strip())
    if use_ai_study_assets and has_api_key and (sessions or tud_doc):
        try:
            kb_text = _collect_knowledge_text_for_course(workspace, sessions, tud_doc)
            study_assets = generate_course_study_assets(
                course_title=course.title,
                domain=course.domain,
                knowledge_context=kb_text,
            )
            flashcards = study_assets.get("flashcards") or []
            audio_overview = study_assets.get("audio_overview") or {}
        except Exception as exc:
            print(f"[Course Study Asset Fallback] {exc}")

    fallback_cards, fallback_audio = _extract_fallback_flashcards_and_audio(
        workspace, course.title, sessions, tud_doc
    )
    if not flashcards:
        flashcards = fallback_cards
    if not audio_overview or not audio_overview.get("chapters"):
        audio_overview = fallback_audio

    # Build Visual Image Gallery across all captured DB frames
    visual_gallery: List[Dict[str, Any]] = []
    for sess in sessions:
        for fm in sess.media_assets.filter(asset_kind="frame")[:8]:
            ts_fmt = format_seconds(fm.timestamp_seconds or 0)
            visual_gallery.append(
                {
                    "media_id": fm.id,
                    "filename": fm.filename,
                    "timestamp": ts_fmt,
                    "session_id": sess.id,
                    "session_name": sess.name,
                    "caption": f"{sess.name} — Keyframe at {ts_fmt}",
                }
            )

    modules: List[Dict[str, Any]] = []
    total_minutes = 0

    # Module 1: Executive Audio Overview (Podcast Walkthrough)
    if audio_overview.get("chapters"):
        est = max(4, len(audio_overview["chapters"]) * 2)
        total_minutes += est
        audio_media = None
        for s in sessions:
            pm = s.primary_media
            if pm and pm.asset_kind == "audio":
                audio_media = pm
                break
        modules.append(
            {
                "section": "1. Course Briefing & Visuals",
                "step_key": "course_audio_overview",
                "kind": "audio_overview",
                "kind_label": "Audio Overview",
                "icon": "headphones",
                "title": audio_overview.get("title") or "Executive Audio Overview",
                "subtitle": f"{len(audio_overview['chapters'])} Spoken Briefing Chapters • Interactive Player",
                "estimated_mins": est,
                "audio_media_id": audio_media.id if audio_media else None,
            }
        )

    # Module: Visual Architecture Gallery (Images & Frames)
    if visual_gallery:
        total_minutes += 5
        modules.append(
            {
                "section": "1. Course Briefing & Visuals",
                "step_key": "course_visual_gallery",
                "kind": "images_gallery",
                "kind_label": "Visual Diagrams & Images",
                "icon": "images",
                "title": "Visual Architecture & Screen Gallery",
                "subtitle": f"{len(visual_gallery)} Captured Engineering Keyframes & Visual References",
                "estimated_mins": 5,
            }
        )

    # Module 2: Video Lessons (with Bit Videos / Concept Chapters) + Transcripts + SOPs
    for sess_idx, sess in enumerate(sessions, start=1):
        primary_media = sess.primary_media
        frames = [
            {
                "media_id": fm.id,
                "filename": fm.filename,
                "timestamp": format_seconds(fm.timestamp_seconds or 0),
            }
            for fm in sess.media_assets.filter(asset_kind="frame")[:12]
        ]
        bit_clips = _build_session_bit_clips(sess)

        if primary_media or sess.source_url:
            mins = parse_minutes_from_duration(sess.duration)
            total_minutes += mins
            modules.append(
                {
                    "section": "2. Video Lessons & Concept Bites",
                    "step_key": f"sess_{sess.id}_video",
                    "kind": "video",
                    "kind_label": "Video Lesson & Bit Clips",
                    "icon": "play-circle",
                    "title": f"Lesson {sess_idx}: {sess.name}",
                    "subtitle": f"SME: {sess.sme_name or 'Engineering SME'} • {sess.duration or f'{mins} min'}"
                    + (f" • {len(bit_clips)} Micro-Bites" if bit_clips else ""),
                    "estimated_mins": mins,
                    "session_id": sess.id,
                    "session_name": sess.name,
                    "source_url": sess.source_url or "",
                    "media_id": primary_media.id if primary_media else None,
                    "asset_kind": primary_media.asset_kind if primary_media else "video",
                    "frames": frames,
                    "bit_clips": bit_clips,
                }
            )

        trans_doc = sess.documents.filter(doc_type="TRANSCRIPT").first()
        if trans_doc:
            total_minutes += 8
            modules.append(
                {
                    "section": "3. Study Guides, SOPs & TUD Book",
                    "step_key": f"sess_{sess.id}_transcript",
                    "kind": "transcript",
                    "kind_label": "Master Transcript",
                    "icon": "file-text",
                    "title": f"Transcript: {sess.name}",
                    "subtitle": f"Published Snapshot v{trans_doc.version}",
                    "estimated_mins": 8,
                    "session_id": sess.id,
                    "doc_id": trans_doc.id,
                    "doc_version": trans_doc.version,
                    "doc_title": trans_doc.title,
                    "doc_updated_at": trans_doc.updated_at.isoformat(),
                    "content_snapshot": trans_doc.content,
                }
            )

        sop_doc = sess.documents.filter(doc_type="SOP").first()
        if sop_doc:
            total_minutes += 10
            modules.append(
                {
                    "section": "3. Study Guides, SOPs & TUD Book",
                    "step_key": f"sess_{sess.id}_sop",
                    "kind": "sop",
                    "kind_label": "Technical SOP",
                    "icon": "clipboard-list",
                    "title": f"Technical SOP: {sess.name}",
                    "subtitle": f"Published Standard Operating Procedure v{sop_doc.version}",
                    "estimated_mins": 10,
                    "session_id": sess.id,
                    "doc_id": sop_doc.id,
                    "doc_version": sop_doc.version,
                    "doc_title": sop_doc.title,
                    "doc_updated_at": sop_doc.updated_at.isoformat(),
                    "content_snapshot": sop_doc.content,
                }
            )

    if tud_doc:
        total_minutes += 15
        modules.append(
            {
                "section": "3. Study Guides, SOPs & TUD Book",
                "step_key": f"ws_tud_{tud_doc.id}",
                "kind": "tud",
                "kind_label": "Technical Understanding Book (TUD)",
                "icon": "book-open",
                "title": f"Architecture Book: {workspace.name}",
                "subtitle": f"Published Consolidated TUD v{tud_doc.version}",
                "estimated_mins": 15,
                "doc_id": tud_doc.id,
                "doc_version": tud_doc.version,
                "doc_title": tud_doc.title,
                "doc_updated_at": tud_doc.updated_at.isoformat(),
                "content_snapshot": tud_doc.content,
            }
        )

    # Module 4: Interactive Flip Flashcards Deck
    if flashcards:
        total_minutes += 6
        modules.append(
            {
                "section": "4. Interactive Flashcards",
                "step_key": "course_flashcards",
                "kind": "flashcards",
                "kind_label": "Interactive Flashcards",
                "icon": "layers",
                "title": f"Active Recall Flashcards ({len(flashcards)} Cards)",
                "subtitle": "Interactive flip cards covering architecture, CLI commands & troubleshooting",
                "estimated_mins": 6,
            }
        )

    # Module 5: Final Certification Assessments
    for assess in assessments:
        mins = max(10, assess.question_count * 2)
        total_minutes += mins
        modules.append(
            {
                "section": "5. Certification Exam",
                "step_key": f"assess_{assess.id}",
                "kind": "assessment",
                "kind_label": "Certification Assessment",
                "icon": "award",
                "title": assess.title,
                "subtitle": f"{assess.question_count} Questions • {assess.pass_percentage}% Required to Earn Certificate",
                "estimated_mins": mins,
                "assessment_id": assess.id,
                "assessment_title": assess.title,
                "assessment_description": assess.description,
                "pass_percentage": assess.pass_percentage,
                "question_count": assess.question_count,
                "assessment_updated_at": assess.created_at.isoformat(),
            }
        )

    for idx, mod in enumerate(modules, start=1):
        mod["index"] = idx
        mod["total"] = len(modules)

    course.curriculum_snapshot = modules
    course.flashcards_json = flashcards
    course.audio_overview_script = audio_overview
    course.visual_gallery_json = visual_gallery
    course.estimated_minutes = max(10, total_minutes)
    course.snapshot_updated_at = timezone.now()
    if updated_by and getattr(updated_by, "is_authenticated", False):
        course.snapshot_updated_by = updated_by
    course.save()
    return course


def hydrate_frozen_course_modules(
    course: Course, user=None
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Read frozen curriculum modules ONLY from Course.curriculum_snapshot (never leaking unpublished Workspace edits)."""
    from core.models import Assessment, AssessmentAttempt, Document, Session

    snapshot = list(course.curriculum_snapshot or [])
    stats = {
        "videos": 0,
        "transcripts": 0,
        "sops": 0,
        "tud": 0,
        "assessments": 0,
        "flashcards": len(course.flashcards_json or []),
        "images": len(course.visual_gallery_json or []),
        "has_audio_overview": bool((course.audio_overview_script or {}).get("chapters")),
        "total_minutes": course.estimated_minutes,
    }

    doc_ids = {m["doc_id"] for m in snapshot if m.get("doc_id")}
    docs_by_id = {d.id: d for d in Document.objects.filter(id__in=doc_ids)}
    sess_ids = {m["session_id"] for m in snapshot if m.get("session_id")}
    sessions_by_id = {s.id: s for s in Session.objects.filter(id__in=sess_ids)}
    assess_ids = {m["assessment_id"] for m in snapshot if m.get("assessment_id")}
    assess_by_id = {a.id: a for a in Assessment.objects.filter(id__in=assess_ids)}

    modules: List[Dict[str, Any]] = []
    for idx, raw in enumerate(snapshot, start=1):
        mod = dict(raw)
        mod["index"] = idx
        mod["total"] = len(snapshot)
        kind = mod.get("kind")

        if kind == "video":
            stats["videos"] += 1
            mod["session"] = sessions_by_id.get(mod.get("session_id"))
        elif kind == "transcript":
            stats["transcripts"] += 1
            mod["document"] = docs_by_id.get(mod.get("doc_id"))
        elif kind == "sop":
            stats["sops"] += 1
            mod["document"] = docs_by_id.get(mod.get("doc_id"))
        elif kind == "tud":
            stats["tud"] += 1
            mod["document"] = docs_by_id.get(mod.get("doc_id"))
        elif kind == "assessment":
            stats["assessments"] += 1
            assess = assess_by_id.get(mod.get("assessment_id"))
            mod["assessment"] = assess
            latest = None
            has_passed = False
            if assess and user and getattr(user, "is_authenticated", False):
                latest = AssessmentAttempt.objects.filter(assessment=assess, user=user).first()
                has_passed = AssessmentAttempt.objects.filter(
                    assessment=assess, user=user, passed=True
                ).exists()
            mod["latest_attempt"] = latest
            mod["passed"] = has_passed

        modules.append(mod)

    return modules, stats


def get_course_pending_updates(course: Course) -> Dict[str, Any]:
    """Compare live Workspace artifacts against the frozen Course snapshot so SMEs/Managers know when to push updates."""
    if not course or not course.snapshot_updated_at:
        return {"has_updates": False, "changes": [], "summary": ""}

    ws = course.workspace
    snapshot = list(course.curriculum_snapshot or [])
    snap_docs = {
        m["doc_id"]: (m.get("doc_version"), m.get("doc_updated_at"), m.get("content_snapshot"))
        for m in snapshot
        if m.get("doc_id")
    }
    snap_session_ids = {m["session_id"] for m in snapshot if m.get("session_id")}
    snap_assess_ids = {m["assessment_id"] for m in snapshot if m.get("assessment_id")}

    changes: List[str] = []

    for sess in ws.sessions.all():
        if (sess.primary_media or sess.source_url) and sess.id not in snap_session_ids:
            changes.append(f"New video session added: {sess.name}")

        for doc in sess.documents.filter(doc_type__in=["TRANSCRIPT", "SOP"]):
            if doc.id not in snap_docs:
                changes.append(f"New {doc.doc_type} published for session '{sess.name}'")
            else:
                ver, _, content_snap = snap_docs[doc.id]
                if doc.version != ver or (content_snap is not None and doc.content != content_snap):
                    changes.append(f"{doc.doc_type} updated for '{sess.name}' (v{ver} -> v{doc.version})")

    live_tud = (
        ws.documents.filter(doc_type__in=["TUD", "SUD"], session__isnull=True)
        .order_by("-version", "-id")
        .first()
    )
    if live_tud:
        if live_tud.id not in snap_docs:
            changes.append(f"New Workspace TUD v{live_tud.version} created")
        else:
            ver, _, content_snap = snap_docs[live_tud.id]
            if live_tud.version != ver or (content_snap is not None and live_tud.content != content_snap):
                changes.append(f"Workspace TUD updated (v{ver} -> v{live_tud.version})")

    for assess in ws.assessments.all():
        if assess.id not in snap_assess_ids:
            changes.append(f"New Certification Assessment added: {assess.title}")

    return {
        "has_updates": len(changes) > 0,
        "changes": changes,
        "summary": f"{len(changes)} pending workspace update{'s' if len(changes) != 1 else ''}" if changes else "",
    }
