"""Background AI processing & DB-compressed ingestion pipeline for LTSS.ai."""

import os
import tempfile
import time
from typing import Any, Dict, Optional

from app.services.gemini_service import (
    format_clean_full_transcript,
    generate_multimodal_transcript,
    refine_transcript_document,
    repair_and_parse_json_transcript,
)
from app.services.ingestion_service import (
    download_from_google_drive,
    download_video_url,
    extract_gdrive_id,
    format_seconds,
)
from core.models import CompressedMedia, Document, Session, TranscriptSegment
from core.services.media_compression import (
    compress_and_store_video,
    extract_and_compress_frames_to_db,
    materialize_session_video_temp,
)

PROCESSING_PROGRESS: Dict[int, Dict[str, Any]] = {}


def _probe_video_duration_seconds(video_path: str, existing_duration: str = "") -> float:
    """Measure exact duration in seconds from video file, falling back to formatted session duration."""
    try:
        import cv2
        cap = cv2.VideoCapture(video_path)
        if cap.isOpened():
            fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
            total = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
            cap.release()
            if fps > 0 and total > 0:
                return float(total / fps)
    except Exception:
        pass
    parts = [p.strip() for p in (existing_duration or "").split(":") if p.strip().isdigit()]
    if len(parts) == 2:
        return float(int(parts[0]) * 60 + int(parts[1]))
    if len(parts) == 3:
        return float(int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2]))
    return 0.0


def _estimate_total_pipeline_seconds(dur_sec: float = 0.0, needs_download: bool = False) -> int:
    """Estimate realistic end-to-end transcript extraction & refinement duration."""
    base = 22 if needs_download else 12
    if dur_sec and dur_sec > 0:
        ai_work = int(20 + (float(dur_sec) * 0.24))
    else:
        ai_work = 36
    return max(30, min(900, base + ai_work))


def set_processing_progress(
    session_id: int,
    stage: int,
    stage_name: str,
    details: str,
    percent: int,
    error: Optional[str] = None,
    estimated_total_seconds: Optional[int] = None,
):
    now = time.time()
    existing = PROCESSING_PROGRESS.get(session_id, {})
    start = existing.get("start_time", now)
    elapsed = max(0, int(now - start))
    eta_total = int(
        estimated_total_seconds
        or existing.get("estimated_total_seconds")
        or 48
    )
    eta_total = max(25, eta_total)
    if error or percent >= 100:
        rem = 0
    else:
        rem = max(0, eta_total - elapsed)
    PROCESSING_PROGRESS[session_id] = {
        "status": "error" if error else ("completed" if percent >= 100 else "processing"),
        "stage": stage,
        "stage_name": stage_name,
        "details": details,
        "percent": percent,
        "start_time": start,
        "elapsed_seconds": elapsed,
        "estimated_total_seconds": eta_total,
        "estimated_remaining_seconds": rem,
        "error": error,
    }


def _download_remote_into_db(sess: Session) -> Optional[str]:
    """Download from URL / GDrive / SharePoint into a temporary file, compress into DB, return error or None."""
    if not sess.source_url:
        return "No video URL or file uploaded for this session."

    tmp_dir = tempfile.mkdtemp(prefix=f"ltss_dl_{sess.id}_")
    try:
        if sess.source_type == "gdrive":
            file_id = extract_gdrive_id(sess.source_url)
            if not file_id:
                return "Could not parse Google Drive file ID from URL."
            dest = os.path.join(tmp_dir, f"session_{sess.id}_gdrive.mp4")
            ok = download_from_google_drive(file_id, dest)
            if not ok:
                return "Google Drive download failed or file is not publicly shared."
            compress_and_store_video(sess, dest, os.path.basename(dest), delete_source=True)
        else:
            saved_path, file_name, dur_sec = download_video_url(sess.source_url, sess.id)
            if dur_sec > 0:
                sess.duration = format_seconds(dur_sec)
                sess.save(update_fields=["duration"])
            compress_and_store_video(sess, saved_path, file_name, delete_source=True)
        return None
    except Exception as exc:
        return str(exc)
    finally:
        try:
            for item in os.listdir(tmp_dir):
                os.remove(os.path.join(tmp_dir, item))
            os.rmdir(tmp_dir)
        except OSError:
            pass


def execute_ai_pipeline(session_id: int, target_language: Optional[str] = None):
    """Run frame compression into DB, Gemini transcription, and transcript generation."""
    from typing import Optional as _Opt
    from app.config import get_setting

    eff_lang = (target_language or get_setting("default_language", "en") or "en").strip() or "en"
    sess = Session.objects.select_related("workspace").filter(id=session_id).first()
    if not sess:
        return

    try:
        known_dur = _probe_video_duration_seconds("", sess.duration or "")
        init_eta = _estimate_total_pipeline_seconds(
            known_dur, needs_download=not sess.has_video_blob
        )
        set_processing_progress(
            session_id,
            1,
            "Compressed Media Prep",
            "Loading compressed video blob from database...",
            8,
            estimated_total_seconds=init_eta,
        )

        if not sess.has_video_blob:
            if sess.source_url:
                set_processing_progress(
                    session_id,
                    1,
                    "Remote Media Ingestion & DB Compression",
                    f"Downloading and compressing media from {sess.get_source_type_display()}...",
                    12,
                )
                dl_err = _download_remote_into_db(sess)
                if dl_err:
                    sess.status = "error"
                    sess.error_message = dl_err
                    sess.save(update_fields=["status", "error_message", "updated_at"])
                    set_processing_progress(session_id, 1, "Ingestion Failed", dl_err, 0, error=dl_err)
                    return
            else:
                err = "No uploaded video blob found in DB for this session."
                sess.status = "error"
                sess.error_message = err
                sess.save(update_fields=["status", "error_message", "updated_at"])
                set_processing_progress(session_id, 1, "No Media", err, 0, error=err)
                return

        with materialize_session_video_temp(sess) as tmp_video_path:
            if not tmp_video_path or not os.path.exists(tmp_video_path):
                err = "Unable to materialize compressed DB media for analysis."
                sess.status = "error"
                sess.error_message = err
                sess.save(update_fields=["status", "error_message", "updated_at"])
                set_processing_progress(session_id, 1, "Read Error", err, 0, error=err)
                return

            set_processing_progress(
                session_id,
                1,
                "Visual Frame Extraction",
                "Extracting deduplicated WebP keyframes directly into compressed DB...",
                22,
            )
            frames = extract_and_compress_frames_to_db(sess, tmp_video_path)
            dur_sec = _probe_video_duration_seconds(tmp_video_path, sess.duration)
            if dur_sec > 0 and (not sess.duration or sess.duration in ("00:00", "0:00", "Pending", "Auto", "Unknown")):
                sess.duration = format_seconds(dur_sec)
                sess.save(update_fields=["duration"])
            set_processing_progress(
                session_id,
                1,
                "Visual Frame Extraction",
                f"Stored {len(frames)} compressed keyframes in DB.",
                30,
                estimated_total_seconds=_estimate_total_pipeline_seconds(dur_sec, False),
            )

            set_processing_progress(
                session_id,
                2,
                "Multimodal AI Transcription",
                "Streaming complete video timeline to Gemini for grounded transcription...",
                45,
            )
            raw_segments = generate_multimodal_transcript(
                file_path=tmp_video_path,
                sme_name=sess.sme_name or "SME",
                session_name=sess.name,
                duration_seconds=dur_sec,
                target_language=eff_lang,
            )

        if not Session.objects.filter(id=session_id).exists():
            return

        set_processing_progress(
            session_id,
            2,
            "Visual Frame Alignment",
            f"Aligning {len(raw_segments)} dialogue segments with compressed DB frames...",
            65,
        )

        # Unpack nested JSON segments if Gemini wrapped any
        transcript_segments = []
        for seg in raw_segments:
            t_str = str(seg.get("text", "")).strip()
            if "timestamp_seconds" in t_str and ("[" in t_str or "{" in t_str):
                recovered = repair_and_parse_json_transcript(t_str, sess.sme_name or "SME")
                if recovered:
                    transcript_segments.extend(recovered)
                    continue
            transcript_segments.append(seg)

        TranscriptSegment.objects.filter(session=sess).delete()
        last_img_path = None
        used_frame_ids = set()
        for idx, seg in enumerate(transcript_segments):
            ts_sec = float(seg.get("timestamp_seconds", 0.0))
            ts_fmt = seg.get("timestamp_formatted", format_seconds(ts_sec))
            spk = seg.get("speaker", sess.sme_name or "SME")
            txt = seg.get("text", "")

            matched_img = None
            matched_media_id = None
            vis_lower = str(seg.get("visual_summary", "")).lower()
            is_non_technical = any(
                tok in vis_lower
                for tok in (
                    "b-roll",
                    "cutaway",
                    "meme",
                    "reaction clip",
                    "talking head",
                    "webcam",
                    "speaker camera",
                    "speaker face",
                    "intro logo",
                    "outro",
                    "title bumper",
                    "off-topic",
                )
            )
            if frames and not is_non_technical:
                candidates = [f for f in frames if abs(f["timestamp_seconds"] - ts_sec) <= 20.0]
                if candidates:
                    closest = min(candidates, key=lambda f: abs(f["timestamp_seconds"] - ts_sec))
                    if closest["image_path"] != last_img_path:
                        matched_img = closest["image_path"]
                        matched_media_id = closest["media_id"]
                        last_img_path = matched_img
                        if matched_media_id:
                            used_frame_ids.add(matched_media_id)

            TranscriptSegment.objects.create(
                session=sess,
                timestamp_seconds=ts_sec,
                timestamp_formatted=ts_fmt,
                speaker=spk,
                text=txt,
                frame_media_id=matched_media_id,
                image_path=matched_img or "",
                order_idx=idx,
            )

        # Remove unwanted/unreferenced filler screenshots so only required technical visuals stay in DB
        if used_frame_ids:
            CompressedMedia.objects.filter(session=sess, asset_kind="frame").exclude(
                id__in=used_frame_ids
            ).delete()
            frames = [f for f in frames if f.get("media_id") in used_frame_ids]

        set_processing_progress(
            session_id,
            3,
            "Transcript Synthesis",
            "Synthesizing clean technical Master Transcript...",
            85,
        )

        base_trans_content = format_clean_full_transcript(
            app_name=sess.workspace.name,
            session_name=sess.name,
            sme_name=sess.sme_name or "SME",
            sme_email=sess.sme_email or "",
            duration=sess.duration,
            transcript_segments=transcript_segments,
            frames=frames,
        )
        try:
            set_processing_progress(
                session_id,
                3,
                "Technical Editorial Refinement",
                "Refining spoken dialogue into chaptered technical prose with DB screenshots...",
                90,
            )
            trans_content = refine_transcript_document(
                app_name=sess.workspace.name,
                session_name=sess.name,
                sme_name=sess.sme_name or "SME",
                sme_email=sess.sme_email or "",
                duration=sess.duration,
                raw_transcript_md=base_trans_content,
                frames=frames,
                target_language=eff_lang,
            )
        except Exception as ref_err:
            print(f"[Transcript Refinement Fallback] {ref_err}")
            trans_content = base_trans_content

        trans_doc = Document.objects.filter(session=sess, doc_type="TRANSCRIPT").first()
        if not trans_doc:
            Document.objects.create(
                session=sess,
                workspace=sess.workspace,
                doc_type="TRANSCRIPT",
                title=f"Master Transcript: {sess.name}",
                content=trans_content,
                version=1,
                status="draft",
            )
        else:
            trans_doc.content = trans_content
            trans_doc.version += 1
            trans_doc.save(update_fields=["content", "version", "updated_at"])

        try:
            from core.services.i18n_service import seed_markdown_translation

            seed_markdown_translation(trans_content, eff_lang, kind="transcript")
        except Exception:
            pass

        Session.objects.filter(id=session_id).update(
            status="transcribed", error_message=""
        )
        set_processing_progress(
            session_id,
            4,
            "Complete",
            "Compressed media stored in DB and Master Transcript ready.",
            100,
        )
    except Exception as exc:
        print(f"[AI Pipeline Error] session {session_id}: {exc}")
        Session.objects.filter(id=session_id).update(
            status="error", error_message=str(exc)
        )
        set_processing_progress(session_id, 1, "Pipeline Error", str(exc), 0, error=str(exc))
