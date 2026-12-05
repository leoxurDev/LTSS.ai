"""Snapshot builder, micro-learning clips, conceptual flashcards, audio overview & pending-update detection."""

import re
from typing import Any, Dict, List, Optional, Tuple

from django.utils import timezone

from app.config import get_setting
from app.services.gemini_service import generate_course_study_assets
from app.services.ingestion_service import format_seconds
from core.models import Course, Document, Session, Workspace

_NON_CONCEPT_HEADINGS = (
    "table of contents",
    "book map",
    "monograph",
    "document control",
    "document overview",
    "plain-english summary",
    "plain english summary",
    "purpose",
    "objective",
    "scope",
    "intended audience",
    "audience",
    "how to use",
    "prerequisites",
    "sign-off",
    "sign off",
    "escalation contact",
    "revision history",
    "revision log",
    "knowledge transfer sign",
    "appendix",
    "approval",
    "summary",
    "conclusion",
    "next steps",
    "references",
    "executive summary",
)

_CHATTER_FILLER_TOKENS = (
    "hello everyone",
    "welcome back",
    "good morning",
    "good afternoon",
    "thank you for watching",
    "like and subscribe",
    "see you in the next",
)


def _is_conceptual_heading(heading: str) -> bool:
    """Filter out Table of Contents, Purpose/Overview templates, and metadata boilerplate."""
    h = re.sub(r"^\d+(?:\.\d+)*[.):]?\s*", "", (heading or "")).strip().lower()
    if len(h) < 4:
        return False
    return not any(tok in h for tok in _NON_CONCEPT_HEADINGS)


def is_valid_flashcard(card: Dict[str, Any]) -> bool:
    """Reject boilerplate TOC/Purpose/Overview flashcards from both live and legacy caches."""
    front = str((card or {}).get("front") or "").strip()
    back = str((card or {}).get("back") or "").strip()
    if not front or not back or len(back) < 10:
        return False
    low = front.lower()
    if "what are the key operational points for:" in low:
        inner = low.split("what are the key operational points for:", 1)[1].strip(" ?.")
        if not _is_conceptual_heading(inner):
            return False
    for tok in ("book map", "table of contents", "document overview", "plain-english summary", "monograph"):
        if tok in low:
            return False
    return _is_conceptual_heading(front)


def extract_cited_media_ids_from_docs(workspace: Workspace) -> set:
    """Collect media IDs explicitly referenced inside SOP and TUD technical documents."""
    cited = set()
    for doc in Document.objects.filter(
        workspace=workspace, doc_type__in=["SOP", "TUD", "SUD"]
    ):
        for m in re.findall(r"/media/db/(\d+)/", doc.content or ""):
            cited.add(int(m))
    return cited


def select_required_technical_frames(
    sess: Session, cited_media_ids: set, limit: int = 6
) -> List[Dict[str, Any]]:
    """Return strictly required technical images (SOP/TUD cited first, then technical transcript alignments)."""
    assets_qs = sess.media_assets.filter(asset_kind="frame")
    assets_map = {fm.id: fm for fm in assets_qs}
    if not assets_map:
        return []

    chosen_ids: List[int] = []
    for mid in assets_map:
        if mid in cited_media_ids:
            chosen_ids.append(mid)

    if not chosen_ids:
        for seg in sess.transcript_segments.filter(frame_media__isnull=False):
            if seg.frame_media_id in assets_map and seg.frame_media_id not in chosen_ids:
                seg_low = (seg.text or "").lower()
                if not any(tok in seg_low for tok in _CHATTER_FILLER_TOKENS):
                    chosen_ids.append(seg.frame_media_id)

    if not chosen_ids and not sess.transcript_segments.exists():
        chosen_ids = list(assets_map.keys())[:2]

    result: List[Dict[str, Any]] = []
    for mid in chosen_ids[:limit]:
        fm = assets_map[mid]
        ts_str = format_seconds(fm.timestamp_seconds or 0)
        result.append(
            {
                "media_id": fm.id,
                "filename": fm.filename,
                "timestamp": ts_str,
                "session_id": sess.id,
                "session_name": sess.name,
                "caption": f"{sess.name} — Technical Diagram / Screen at {ts_str}",
            }
        )
    return result


def get_curated_visual_gallery(course: Course) -> List[Dict[str, Any]]:
    """Return ONLY live, SOP/TUD-required or non-filler technical gallery images for a Course."""
    from core.models import CompressedMedia

    existing_frame_ids = set(
        CompressedMedia.objects.filter(
            session__workspace=course.workspace, asset_kind="frame"
        ).values_list("id", flat=True)
    )
    if not existing_frame_ids:
        return []
    cited_ids = extract_cited_media_ids_from_docs(course.workspace)
    curated: List[Dict[str, Any]] = []
    seen_ids = set()
    for g in (course.visual_gallery_json or []):
        mid = g.get("media_id")
        if mid and mid in existing_frame_ids and mid not in seen_ids:
            if not cited_ids or mid in cited_ids:
                seen_ids.add(mid)
                curated.append(g)
    if not cited_ids:
        curated = curated[:6]
    return curated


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


def _clean_plain_markdown(body: str) -> str:
    plain = re.sub(r"```[\s\S]*?```", "", body or "")
    plain = re.sub(r"!\[.*?\]\([^)]+\)", "", plain)
    plain = re.sub(r"\|.*\|", "", plain)  # drop markdown tables/control grids
    plain = re.sub(r"[#>*`\[\]]", "", plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain


def _extract_fallback_flashcards_and_audio(
    workspace: Workspace,
    course_title: str,
    sessions: List[Session],
    tud_doc: Optional[Document],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Build conceptual flashcards (excluding TOC/metadata) and audio briefing strictly from real artifacts."""
    cards: List[Dict[str, Any]] = []
    chapters: List[Dict[str, Any]] = []
    seen_fronts = set()

    def _add_card(topic: str, front: str, back: str, hint: str = ""):
        clean_front = front.strip()[:220]
        if clean_front.lower() in seen_fronts:
            return
        if clean_front and back and len(back.strip()) >= 12 and len(cards) < 12:
            seen_fronts.add(clean_front.lower())
            cards.append(
                {
                    "id": len(cards) + 1,
                    "topic": topic[:50],
                    "front": clean_front,
                    "back": back.strip()[:420],
                    "hint": hint.strip()[:140],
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
            if not in_code and (stripped.startswith("## ") or stripped.startswith("### ")):
                if current_h and buf:
                    sections.append((current_h, "\n".join(buf).strip()))
                current_h = re.sub(r"^#+\s*(?:\d+(?:\.\d+)*[.:]?\s*)?", "", stripped).strip()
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
            "heading": f"Course Introduction: {course_title}",
            "text": (
                f"Welcome to {course_title} ({workspace.domain}). "
                f"This structured course brings together {len(sessions)} engineering lesson(s), "
                f"interactive SOP guides, architecture diagrams, recall flashcards, and certification checks."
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

        # 1) Prioritize bold Term: Definition bullets for crisp recall cards
        for m in re.finditer(r"[-*]\s+\*\*([^*:\n]{3,65})\*\*\s*[:—-]\s*(.+)", source_doc.content):
            term, definition = m.group(1).strip(), _clean_plain_markdown(m.group(2))
            if _is_conceptual_heading(term) and len(definition) >= 18:
                _add_card(
                    topic=sess.name[:36],
                    front=f"What is the role or meaning of '{term}' in {sess.name}?",
                    back=definition[:340],
                    hint=f"Covered in {sess.name}",
                )

        # 2) Extract CLI / code verification cards
        code_matches = re.findall(r"```(?:bash|sh|python|sql|yaml|json)?\n([\s\S]*?)```", source_doc.content)
        for cm in code_matches[:2]:
            clean_cmd = cm.strip()
            if clean_cmd and not clean_cmd.startswith("flowchart") and not clean_cmd.startswith("graph"):
                first_line = clean_cmd.splitlines()[0].strip()
                _add_card(
                    topic="Operational Command",
                    front=f"Which verified command or snippet is used during '{sess.name}'?",
                    back=clean_cmd[:300],
                    hint=f"Starts with: {first_line[:60]}",
                )

        # 3) Extract real conceptual sections (ignoring metadata & TOC)
        sections = [
            (h, b) for h, b in _extract_markdown_sections(source_doc.content)
            if _is_conceptual_heading(h)
        ]
        summary_points = []
        for heading, body in sections[:4]:
            plain = _clean_plain_markdown(body)
            if len(plain) >= 30 and not plain.lower().startswith("chapter 1:"):
                summary_points.append(f"{heading}: {plain[:200]}")
                _add_card(
                    topic=sess.name[:36],
                    front=f"Explain '{heading}' from {sess.name}",
                    back=plain[:340],
                    hint=f"Lesson: {sess.name}",
                )

        if summary_points:
            chapters.append(
                {
                    "timestamp": f"{elapsed_mins:02d}:00",
                    "speaker": sess.sme_name or "Engineering SME",
                    "heading": f"Lesson Highlight: {sess.name}",
                    "text": " ".join(summary_points[:2]),
                }
            )
            elapsed_mins += 2

    if tud_doc:
        tud_sections = [
            (h, b) for h, b in _extract_markdown_sections(tud_doc.content)
            if _is_conceptual_heading(h)
        ]
        tud_takeaways = []
        for heading, body in tud_sections[:5]:
            plain = _clean_plain_markdown(body)
            if len(plain) >= 35 and "chapter 1:" not in plain[:40].lower():
                tud_takeaways.append(f"{heading}: {plain[:200]}")
                _add_card(
                    topic="Architecture TUD",
                    front=f"How does '{heading}' work in {workspace.name}?",
                    back=plain[:340],
                    hint="Review the Consolidated Architecture Book (TUD)",
                )
        chapters.append(
            {
                "timestamp": f"{elapsed_mins:02d}:00",
                "speaker": "Principal Architect",
                "heading": "End-to-End Architecture & TUD Review",
                "text": " ".join(tud_takeaways[:2])
                if tud_takeaways
                else f"Review the consolidated TUD book for {workspace.name} architecture flows, edge cases, and recovery procedures.",
            }
        )
        elapsed_mins += 1

    chapters.append(
        {
            "timestamp": f"{elapsed_mins:02d}:00",
            "speaker": "Course Host",
            "heading": "Certification Exam Readiness",
            "text": (
                f"Complete every lesson, review the flashcards deck ({max(1, len(cards))} cards), "
                "and pass the final certification exam at 90% or above to unlock your PDF completion certificate."
            ),
        }
    )

    if not cards:
        _add_card(
            topic=workspace.domain or "Architecture",
            front=f"What core workflow does {workspace.name} cover?",
            back=workspace.description or f"{workspace.name} operational procedures, architecture guides, and troubleshooting workflows.",
            hint="Course overview",
        )

    return cards, {
        "title": f"{course_title} — Audio Briefing",
        "summary": f"Guided {len(chapters)}-chapter spoken walkthrough of {workspace.name} lessons, SOPs, and architecture.",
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
    target_language: Optional[str] = None,
) -> Course:
    """Capture a unified, modern Coursera-style Course snapshot (Lessons uniting Video+SOP+Transcript + TUD + Study Studio)."""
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
                target_language=target_language,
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

    cited_media_ids = extract_cited_media_ids_from_docs(workspace)
    visual_gallery: List[Dict[str, Any]] = []
    session_frames_map: Dict[int, List[Dict[str, Any]]] = {}
    for sess in sessions:
        curated = select_required_technical_frames(sess, cited_media_ids, limit=6)
        session_frames_map[sess.id] = curated
        visual_gallery.extend(curated)

    modules: List[Dict[str, Any]] = []
    total_minutes = 0

    # Unified Lesson Modules (each video session combines Video Player + Bit Clips + SOP + Transcript + Frames cleanly!)
    for sess_idx, sess in enumerate(sessions, start=1):
        primary_media = sess.primary_media
        trans_doc = sess.documents.filter(doc_type="TRANSCRIPT").first()
        sop_doc = sess.documents.filter(doc_type="SOP").first()
        frames = session_frames_map.get(sess.id, [])
        bit_clips = _build_session_bit_clips(sess)

        if not (primary_media or sess.source_url or trans_doc or sop_doc):
            continue

        vid_mins = parse_minutes_from_duration(sess.duration) if (primary_media or sess.source_url) else 0
        lesson_mins = max(8, vid_mins + (6 if sop_doc else 0))
        total_minutes += lesson_mins

        materials = []
        if primary_media or sess.source_url:
            materials.append("Video")
        if bit_clips:
            materials.append(f"{len(bit_clips)} Bites")
        if sop_doc:
            materials.append(f"SOP v{sop_doc.version}")
        if trans_doc:
            materials.append("Transcript")
        if frames:
            materials.append(f"{len(frames)} Images")

        modules.append(
            {
                "section": "Core Video & SOP Lessons",
                "step_key": f"sess_{sess.id}_lesson",
                "alias_keys": [
                    f"sess_{sess.id}_video",
                    f"sess_{sess.id}_sop",
                    f"sess_{sess.id}_transcript",
                ],
                "kind": "lesson",
                "kind_label": f"Module {sess_idx}",
                "icon": "play-circle",
                "title": sess.name,
                "subtitle": " • ".join(materials) if materials else f"SME: {sess.sme_name or 'Engineering SME'}",
                "sme_name": sess.sme_name or "Engineering SME",
                "estimated_mins": lesson_mins,
                "session_id": sess.id,
                "session_name": sess.name,
                "source_url": sess.source_url or "",
                "media_id": primary_media.id if primary_media else None,
                "asset_kind": primary_media.asset_kind if primary_media else "video",
                "frames": frames,
                "bit_clips": bit_clips,
                "sop_doc_id": sop_doc.id if sop_doc else None,
                "sop_doc_version": sop_doc.version if sop_doc else None,
                "sop_doc_title": sop_doc.title if sop_doc else None,
                "sop_content_snapshot": sop_doc.content if sop_doc else None,
                "transcript_doc_id": trans_doc.id if trans_doc else None,
                "transcript_doc_version": trans_doc.version if trans_doc else None,
                "transcript_content_snapshot": trans_doc.content if trans_doc else None,
            }
        )

    if tud_doc:
        total_minutes += 15
        modules.append(
            {
                "section": "Architecture Book & Capstone",
                "step_key": f"ws_tud_{tud_doc.id}",
                "kind": "tud",
                "kind_label": "Architecture Book (TUD)",
                "icon": "book-open",
                "title": f"Technical Understanding Book: {workspace.name}",
                "subtitle": f"Published Reference Manual v{tud_doc.version}",
                "estimated_mins": 15,
                "doc_id": tud_doc.id,
                "doc_version": tud_doc.version,
                "doc_title": tud_doc.title,
                "doc_updated_at": tud_doc.updated_at.isoformat(),
                "content_snapshot": tud_doc.content,
            }
        )

    # Study Tools (accessible both via Course Studio Top Bar AND clean Practice Section)
    if audio_overview.get("chapters"):
        est = max(4, len(audio_overview["chapters"]) * 2)
        total_minutes += est
        audio_media = next(
            (s.primary_media for s in sessions if s.primary_media and s.primary_media.asset_kind == "audio"),
            None,
        )
        modules.append(
            {
                "section": "Study Studio (Audio, Visuals & Flashcards)",
                "step_key": "course_audio_overview",
                "kind": "audio_overview",
                "kind_label": "Audio Briefing",
                "icon": "headphones",
                "title": "Executive Audio Briefing",
                "subtitle": f"{len(audio_overview['chapters'])} Spoken Chapters",
                "estimated_mins": est,
                "audio_media_id": audio_media.id if audio_media else None,
            }
        )

    if visual_gallery:
        total_minutes += 5
        modules.append(
            {
                "section": "Study Studio (Audio, Visuals & Flashcards)",
                "step_key": "course_visual_gallery",
                "kind": "images_gallery",
                "kind_label": "Required Visuals",
                "icon": "images",
                "title": "Required Technical Visuals",
                "subtitle": f"{len(visual_gallery)} Curated Diagrams & Screenshots",
                "estimated_mins": 5,
            }
        )

    if flashcards:
        total_minutes += 6
        modules.append(
            {
                "section": "Study Studio (Audio, Visuals & Flashcards)",
                "step_key": "course_flashcards",
                "kind": "flashcards",
                "kind_label": "Flashcards Deck",
                "icon": "layers",
                "title": "Active Recall Flashcards",
                "subtitle": "Interactive 3D concept & command flip cards",
                "estimated_mins": 6,
            }
        )

    for assess in assessments:
        mins = max(10, assess.question_count * 2)
        total_minutes += mins
        modules.append(
            {
                "section": "Final Certification Exam",
                "step_key": f"assess_{assess.id}",
                "kind": "assessment",
                "kind_label": "Certification Exam",
                "icon": "award",
                "title": assess.title,
                "subtitle": f"{assess.question_count} Questions • {assess.pass_percentage}% Pass Threshold",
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


def _normalize_snapshot_to_unified_lessons(snapshot: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Seamlessly upgrade legacy multi-step snapshots into unified Lesson cards while preserving frozen content."""
    if not snapshot:
        return []
    # Already unified if any item has kind == "lesson" or no split sess_*_sop alongside sess_*_video
    has_legacy_split = any(m.get("kind") in ("video", "transcript", "sop") for m in snapshot)
    if not has_legacy_split:
        return snapshot

    lesson_map: Dict[int, Dict[str, Any]] = {}
    lesson_order: List[int] = []
    other_mods: List[Dict[str, Any]] = []

    for m in snapshot:
        k = m.get("kind")
        sid = m.get("session_id")
        if k in ("video", "transcript", "sop") and sid:
            if sid not in lesson_map:
                lesson_order.append(sid)
                lesson_map[sid] = {
                    "section": "Core Video & SOP Lessons",
                    "step_key": f"sess_{sid}_lesson",
                    "alias_keys": [f"sess_{sid}_video", f"sess_{sid}_sop", f"sess_{sid}_transcript"],
                    "kind": "lesson",
                    "kind_label": f"Module {len(lesson_order)}",
                    "icon": "play-circle",
                    "title": m.get("session_name") or re.sub(r"^(?:Lesson \d+:|Transcript:|Technical SOP:)\s*", "", m.get("title", "")).strip(),
                    "subtitle": "",
                    "estimated_mins": 0,
                    "session_id": sid,
                    "session_name": m.get("session_name") or "",
                    "source_url": "",
                    "media_id": None,
                    "asset_kind": "video",
                    "frames": [],
                    "bit_clips": [],
                    "sop_doc_id": None,
                    "sop_doc_version": None,
                    "sop_doc_title": None,
                    "sop_content_snapshot": None,
                    "transcript_doc_id": None,
                    "transcript_doc_version": None,
                    "transcript_content_snapshot": None,
                }
            target = lesson_map[sid]
            target["estimated_mins"] += int(m.get("estimated_mins") or 8)
            if k == "video":
                target["media_id"] = m.get("media_id")
                target["source_url"] = m.get("source_url") or ""
                target["asset_kind"] = m.get("asset_kind") or "video"
                target["frames"] = m.get("frames") or []
                target["bit_clips"] = m.get("bit_clips") or []
            elif k == "sop":
                target["sop_doc_id"] = m.get("doc_id")
                target["sop_doc_version"] = m.get("doc_version")
                target["sop_doc_title"] = m.get("doc_title")
                target["sop_content_snapshot"] = m.get("content_snapshot")
            elif k == "transcript":
                target["transcript_doc_id"] = m.get("doc_id")
                target["transcript_doc_version"] = m.get("doc_version")
                target["transcript_content_snapshot"] = m.get("content_snapshot")
        else:
            other_mods.append(m)

    # Assemble cleanly: Core Lessons -> TUD -> Study Studio -> Assessment
    unified = [lesson_map[sid] for sid in lesson_order]
    for lm in unified:
        mats = []
        if lm.get("media_id") or lm.get("source_url"):
            mats.append("Video")
        if lm.get("bit_clips"):
            mats.append(f"{len(lm['bit_clips'])} Bites")
        if lm.get("sop_doc_id"):
            mats.append(f"SOP v{lm.get('sop_doc_version') or 1}")
        if lm.get("transcript_doc_id"):
            mats.append("Transcript")
        lm["subtitle"] = " • ".join(mats) or "Lesson Module"

    tuds = [m for m in other_mods if m.get("kind") == "tud"]
    studios = [m for m in other_mods if m.get("kind") in ("audio_overview", "images_gallery", "flashcards")]
    exams = [m for m in other_mods if m.get("kind") == "assessment"]
    for t in tuds:
        t["section"] = "Architecture Book & Capstone"
    for s in studios:
        s["section"] = "Study Studio (Audio, Visuals & Flashcards)"
    for e in exams:
        e["section"] = "Final Certification Exam"
    return unified + tuds + studios + exams


def hydrate_frozen_course_modules(
    course: Course, user=None
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Read frozen curriculum modules ONLY from Course.curriculum_snapshot (filtering deleted/unwanted frames)."""
    from core.models import Assessment, AssessmentAttempt, CompressedMedia, Document, Session

    snapshot = _normalize_snapshot_to_unified_lessons(list(course.curriculum_snapshot or []))
    valid_cards = [c for c in (course.flashcards_json or []) if is_valid_flashcard(c)]
    existing_frame_ids = set(
        CompressedMedia.objects.filter(
            session__workspace=course.workspace, asset_kind="frame"
        ).values_list("id", flat=True)
    )
    cited_ids = extract_cited_media_ids_from_docs(course.workspace)
    curated_gallery = get_curated_visual_gallery(course)

    stats = {
        "videos": 0,
        "transcripts": 0,
        "sops": 0,
        "tud": 0,
        "assessments": 0,
        "flashcards": len(valid_cards) or len(course.flashcards_json or []),
        "images": len(curated_gallery),
        "has_audio_overview": bool((course.audio_overview_script or {}).get("chapters")),
        "total_minutes": course.estimated_minutes,
    }

    doc_ids = set()
    sess_ids = set()
    assess_ids = set()
    for m in snapshot:
        for df in ("doc_id", "sop_doc_id", "transcript_doc_id"):
            if m.get(df):
                doc_ids.add(m[df])
        if m.get("session_id"):
            sess_ids.add(m["session_id"])
        if m.get("assessment_id"):
            assess_ids.add(m["assessment_id"])

    docs_by_id = {d.id: d for d in Document.objects.filter(id__in=doc_ids)}
    sessions_by_id = {s.id: s for s in Session.objects.filter(id__in=sess_ids)}
    assess_by_id = {a.id: a for a in Assessment.objects.filter(id__in=assess_ids)}

    modules: List[Dict[str, Any]] = []
    for raw in snapshot:
        mod = dict(raw)
        kind = mod.get("kind")

        if kind == "images_gallery":
            if not curated_gallery:
                continue
            mod["title"] = "Required Technical Visuals"
            mod["subtitle"] = f"{len(curated_gallery)} Curated Diagrams & Screenshots"
        elif kind == "audio_overview":
            mod["title"] = "Executive Audio Briefing"
        elif kind == "flashcards":
            mod["title"] = "Active Recall Flashcards"

        if kind == "lesson":
            if mod.get("media_id") or mod.get("source_url"):
                stats["videos"] += 1
            if mod.get("transcript_doc_id"):
                stats["transcripts"] += 1
            if mod.get("sop_doc_id"):
                stats["sops"] += 1
            mod["frames"] = [
                fm for fm in (mod.get("frames") or [])
                if fm.get("media_id") in existing_frame_ids
                and (not cited_ids or fm.get("media_id") in cited_ids)
            ]
            mod["session"] = sessions_by_id.get(mod.get("session_id"))
        elif kind == "video":
            stats["videos"] += 1
            mod["frames"] = [
                fm for fm in (mod.get("frames") or [])
                if fm.get("media_id") in existing_frame_ids
                and (not cited_ids or fm.get("media_id") in cited_ids)
            ]
            mod["session"] = sessions_by_id.get(mod.get("session_id"))
        elif kind in ("transcript", "sop", "tud"):
            if kind == "tud":
                stats["tud"] += 1
            elif kind == "sop":
                stats["sops"] += 1
            else:
                stats["transcripts"] += 1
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

    for idx, mod in enumerate(modules, start=1):
        mod["index"] = idx
        mod["total"] = len(modules)

    return modules, stats


def get_course_pending_updates(course: Course) -> Dict[str, Any]:
    """Compare live Workspace artifacts against the frozen Course snapshot so SMEs/Managers know when to push updates."""
    if not course or not course.snapshot_updated_at:
        return {"has_updates": False, "changes": [], "summary": ""}

    ws = course.workspace
    snapshot = list(course.curriculum_snapshot or [])
    snap_docs: Dict[int, Tuple[Any, Any]] = {}
    snap_session_ids = set()
    snap_assess_ids = set()

    for m in snapshot:
        if m.get("session_id"):
            snap_session_ids.add(m["session_id"])
        if m.get("assessment_id"):
            snap_assess_ids.add(m["assessment_id"])
        if m.get("doc_id"):
            snap_docs[m["doc_id"]] = (m.get("doc_version"), m.get("content_snapshot"))
        if m.get("sop_doc_id"):
            snap_docs[m["sop_doc_id"]] = (m.get("sop_doc_version"), m.get("sop_content_snapshot"))
        if m.get("transcript_doc_id"):
            snap_docs[m["transcript_doc_id"]] = (m.get("transcript_doc_version"), m.get("transcript_content_snapshot"))

    changes: List[str] = []

    for sess in ws.sessions.all():
        if (sess.primary_media or sess.source_url) and sess.id not in snap_session_ids:
            changes.append(f"New video session added: {sess.name}")

        for doc in sess.documents.filter(doc_type__in=["TRANSCRIPT", "SOP"]):
            if doc.id not in snap_docs:
                changes.append(f"New {doc.doc_type} created for session '{sess.name}'")
            else:
                ver, content_snap = snap_docs[doc.id]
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
            ver, content_snap = snap_docs[live_tud.id]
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
