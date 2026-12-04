"""Compressed database media pipeline for LTSS.ai.

Transcodes/compresses uploaded videos (via bundled imageio-ffmpeg H.264 + zlib)
and extracted keyframes (WebP Q72 + zlib) and stores them inside `CompressedMedia`
to minimize storage utilization while removing bulky temporary disk files.
"""

from contextlib import contextmanager
import math
import mimetypes
import os
import re
import subprocess
import tempfile
import zlib
from typing import Any, Dict, List, Optional

import cv2
import numpy as np

from app.services.ingestion_service import format_seconds, get_media_duration_seconds
from core.models import CompressedMedia, Session

MAX_UPLOAD_BYTES = 750 * 1024 * 1024  # 750 MB strict upper bound
MAX_PART_DURATION_SECONDS = 3600  # 1 hour max per session part


def validate_media_size_under_limit(size_bytes: int, filename: str = "") -> None:
    """Reject uploads >= 750 MB cleanly before ingestion or DB storage."""
    if size_bytes >= MAX_UPLOAD_BYTES:
        mb = size_bytes / (1024 * 1024)
        label = f"'{filename}' " if filename else ""
        raise ValueError(
            f"Video file {label}is {mb:.1f} MB, which exceeds the strict under-750 MB upload limit. Please compress or split files below 750 MB."
        )


def _get_ffmpeg_exe() -> Optional[str]:
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return None


def _compress_video_with_ffmpeg(src_path: str, dst_path: str) -> bool:
    ffmpeg = _get_ffmpeg_exe()
    if not ffmpeg:
        return False
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        src_path,
        "-vf",
        "scale='min(1280,iw)':-2",
        "-c:v",
        "libx264",
        "-crf",
        "28",
        "-preset",
        "veryfast",
        "-c:a",
        "aac",
        "-b:a",
        "64k",
        "-movflags",
        "+faststart",
        dst_path,
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=600,
            check=False,
        )
        return proc.returncode == 0 and os.path.exists(dst_path) and os.path.getsize(dst_path) > 512
    except Exception as exc:
        print(f"[DB Media Compression] ffmpeg skip/fallback: {exc}")
        return False


def compress_and_store_video(
    session: Session,
    src_path: str,
    filename: str,
    mime_type: Optional[str] = None,
    delete_source: bool = True,
) -> CompressedMedia:
    """Compress an uploaded/downloaded video or audio file and persist it in DB."""
    if not os.path.exists(src_path):
        raise FileNotFoundError(f"Source file not found: {src_path}")

    original_size = os.path.getsize(src_path)
    guessed_mime = mime_type or mimetypes.guess_type(filename)[0] or "video/mp4"
    is_audio = guessed_mime.startswith("audio/") or os.path.splitext(filename)[1].lower() in {
        ".mp3",
        ".wav",
        ".m4a",
        ".aac",
        ".flac",
        ".ogg",
    }
    asset_kind = "audio" if is_audio else "video"

    dur_sec = get_media_duration_seconds(src_path)
    if dur_sec > 0:
        session.duration = format_seconds(dur_sec)

    payload_path = src_path
    compression_method = "zlib"
    stored_filename = filename
    stored_mime = guessed_mime
    temp_transcoded = None

    if not is_audio and original_size > 16 * 1024:
        fd, temp_transcoded = tempfile.mkstemp(suffix=".mp4", prefix=f"ltss_s{session.id}_")
        os.close(fd)
        if _compress_video_with_ffmpeg(src_path, temp_transcoded):
            transcoded_size = os.path.getsize(temp_transcoded)
            if transcoded_size < original_size:
                payload_path = temp_transcoded
                compression_method = "ffmpeg_h264"
                stored_mime = "video/mp4"
                base = os.path.splitext(filename)[0]
                stored_filename = f"{base}.mp4"

    try:
        # Abort gracefully if the user deleted this session while FFmpeg ran
        if not Session.objects.filter(id=session.id).exists():
            return None

        with open(payload_path, "rb") as f:
            raw_bytes = f.read()

        if compression_method == "ffmpeg_h264":
            z_bytes = zlib.compress(raw_bytes, level=6)
            if len(z_bytes) < len(raw_bytes) * 0.95:
                stored_blob = z_bytes
                compression_method = "ffmpeg_h264_zlib"
            else:
                stored_blob = raw_bytes
        else:
            stored_blob = zlib.compress(raw_bytes, level=6)

        compressed_size = len(stored_blob)

        # Re-check existence right before FK write
        if not Session.objects.filter(id=session.id).exists():
            return None

        CompressedMedia.objects.filter(
            session=session, asset_kind__in=["video", "audio"]
        ).delete()

        media = CompressedMedia.objects.create(
            session=session,
            asset_kind=asset_kind,
            filename=stored_filename,
            mime_type=stored_mime,
            compression_method=compression_method,
            original_size_bytes=original_size,
            compressed_size_bytes=compressed_size,
            data_blob=stored_blob,
        )

        Session.objects.filter(id=session.id).update(
            duration=session.duration,
            file_name=stored_filename,
            original_size_bytes=original_size,
            compressed_size_bytes=compressed_size,
            status="uploaded",
            error_message="",
        )
        session.refresh_from_db()
        return media
    finally:
        if temp_transcoded and os.path.exists(temp_transcoded):
            try:
                os.remove(temp_transcoded)
            except OSError:
                pass
        if delete_source and os.path.exists(src_path):
            try:
                os.remove(src_path)
            except OSError:
                pass


def split_video_file_into_parts(
    src_path: str,
    max_part_seconds: int = MAX_PART_DURATION_SECONDS,
    known_duration_seconds: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Split a video file longer than `max_part_seconds` into sequential Part 1, Part 2, ... files."""
    if not os.path.exists(src_path):
        raise FileNotFoundError(f"Source file not found: {src_path}")

    dur_sec = float(known_duration_seconds or 0.0)
    if dur_sec <= 0:
        dur_sec = float(get_media_duration_seconds(src_path) or 0.0)

    if dur_sec <= float(max_part_seconds):
        return [
            {
                "part_idx": 1,
                "path": src_path,
                "duration_seconds": dur_sec,
                "is_original": True,
            }
        ]

    ffmpeg = _get_ffmpeg_exe()
    if not ffmpeg:
        return [
            {
                "part_idx": 1,
                "path": src_path,
                "duration_seconds": dur_sec,
                "is_original": True,
            }
        ]

    num_parts = max(2, int(math.ceil(dur_sec / float(max_part_seconds))))
    ext = os.path.splitext(src_path)[1].lower() or ".mp4"
    if ext not in {".mp4", ".mov", ".mkv", ".webm", ".avi"}:
        ext = ".mp4"

    parts: List[Dict[str, Any]] = []
    for idx in range(num_parts):
        start_s = idx * float(max_part_seconds)
        chunk_s = min(float(max_part_seconds), max(1.0, dur_sec - start_s))
        fd, part_path = tempfile.mkstemp(
            suffix=ext, prefix=f"ltss_part{idx + 1}_"
        )
        os.close(fd)

        # Try stream-copy split first for speed, falling back to clean re-encode if needed
        copied = False
        for mode in ("copy", "encode"):
            cmd = [
                ffmpeg,
                "-y",
                "-ss",
                f"{start_s:.2f}",
                "-i",
                src_path,
                "-t",
                f"{chunk_s:.2f}",
            ]
            if mode == "copy":
                cmd.extend(["-c", "copy", "-avoid_negative_ts", "make_zero", part_path])
            else:
                cmd.extend(
                    [
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-crf",
                        "26",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "64k",
                        "-movflags",
                        "+faststart",
                        part_path,
                    ]
                )
            try:
                proc = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=600,
                    check=False,
                )
                if (
                    proc.returncode == 0
                    and os.path.exists(part_path)
                    and os.path.getsize(part_path) > 512
                ):
                    copied = True
                    break
            except Exception:
                pass

        if copied:
            actual_dur = float(get_media_duration_seconds(part_path) or chunk_s)
            parts.append(
                {
                    "part_idx": idx + 1,
                    "path": part_path,
                    "duration_seconds": actual_dur,
                    "is_original": False,
                }
            )
        elif os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass

    if not parts:
        return [
            {
                "part_idx": 1,
                "path": src_path,
                "duration_seconds": dur_sec,
                "is_original": True,
            }
        ]
    return parts


def compress_and_store_video_with_auto_split(
    session: Session,
    src_path: str,
    filename: str,
    mime_type: Optional[str] = None,
    delete_source: bool = True,
    max_part_seconds: int = MAX_PART_DURATION_SECONDS,
    known_duration_seconds: Optional[float] = None,
) -> List[Session]:
    """Validate < 750 MB size, auto-split > 1 hr videos into Part 1/Part 2 sessions, and compress into DB."""
    if not os.path.exists(src_path):
        raise FileNotFoundError(f"Source file not found: {src_path}")

    validate_media_size_under_limit(os.path.getsize(src_path), filename)

    parts = split_video_file_into_parts(
        src_path,
        max_part_seconds=max_part_seconds,
        known_duration_seconds=known_duration_seconds,
    )

    if len(parts) <= 1:
        compress_and_store_video(
            session,
            src_path,
            filename,
            mime_type=mime_type,
            delete_source=delete_source,
        )
        return [session]

    base_name = re.sub(r"\s*[-\u2014]\s*Part\s+\d+$", "", session.name).strip() or session.name
    stem, ext = os.path.splitext(filename)
    created_sessions: List[Session] = []

    try:
        for part in parts:
            idx = part["part_idx"]
            part_path = part["path"]
            part_filename = f"{stem}_part{idx}{ext or '.mp4'}"
            part_dur_fmt = format_seconds(part.get("duration_seconds") or 0)

            if idx == 1:
                target_sess = session
                target_sess.name = f"{base_name} — Part 1"
                target_sess.duration = part_dur_fmt
                target_sess.save(update_fields=["name", "duration", "updated_at"])
            else:
                target_sess = Session.objects.create(
                    workspace=session.workspace,
                    name=f"{base_name} — Part {idx}",
                    duration=part_dur_fmt,
                    sme_name=session.sme_name,
                    sme_email=session.sme_email,
                    source_type=session.source_type,
                    source_url=session.source_url,
                    status="uploading",
                )

            compress_and_store_video(
                target_sess,
                part_path,
                part_filename,
                mime_type=mime_type,
                delete_source=not part.get("is_original", False),
            )
            created_sessions.append(target_sess)
    finally:
        if delete_source and os.path.exists(src_path):
            try:
                os.remove(src_path)
            except OSError:
                pass

    return created_sessions


def decompress_media_bytes(media: CompressedMedia) -> bytes:
    blob = bytes(media.data_blob)
    try:
        return zlib.decompress(blob)
    except zlib.error:
        return blob


@contextmanager
def materialize_session_video_temp(session: Session):
    """Temporarily restores the compressed DB video onto disk for processing, then removes it."""
    media = session.primary_media
    if not media:
        yield None
        return

    ext = os.path.splitext(media.filename)[1] or ".mp4"
    fd, tmp_path = tempfile.mkstemp(suffix=ext, prefix=f"ltss_proc_{session.id}_")
    os.close(fd)
    try:
        with open(tmp_path, "wb") as f:
            f.write(decompress_media_bytes(media))
        yield tmp_path
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def is_technical_visual_frame(frame) -> bool:
    """Reject dark/blank transitions and blurry talking-head frames; keep diagrams, UI, code, slides."""
    if frame is None or getattr(frame, "size", 0) == 0:
        return False
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if len(frame.shape) == 3 else frame
    mean_luma = float(np.mean(gray))
    std_luma = float(np.std(gray))
    # Skip dead-black / blank wash screens
    if mean_luma < 14.0 or std_luma < 9.5:
        return False

    small = cv2.resize(gray, (320, 180), interpolation=cv2.INTER_AREA)
    lap_var = float(cv2.Laplacian(small, cv2.CV_64F).var())
    edges = cv2.Canny(small, 70, 170)
    edge_density = float(np.count_nonzero(edges)) / float(edges.size)

    # Keep sharp text/UI/diagrams/slides OR clean high-contrast geometric graphics
    if edge_density < 0.005 and lap_var < 18.0:
        return False
    return True


def extract_and_compress_frames_to_db(
    session: Session,
    video_path: str,
    candidate_step_seconds: Optional[float] = None,
    diff_threshold: float = 4.0,
) -> List[Dict[str, Any]]:
    """Extracts perceptually deduplicated keyframes and stores each compressed in DB."""
    CompressedMedia.objects.filter(session=session, asset_kind="frame").delete()

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return []

    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    total_frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    duration_seconds = total_frames / fps if fps > 0 else 0

    if candidate_step_seconds is None:
        if duration_seconds < 180:
            step, max_gap = 3.0, 25.0
        elif duration_seconds < 900:
            step, max_gap = 5.0, 45.0
        elif duration_seconds < 3600:
            step, max_gap = 8.0, 60.0
        else:
            step, max_gap = 15.0, 90.0
    else:
        step = candidate_step_seconds
        max_gap = step * 6.0

    frames_list: List[Dict[str, Any]] = []
    current_sec = 0.0
    last_saved_thumb = None
    last_saved_sec = -999.0

    while current_sec < duration_seconds:
        frame_idx = int(current_sec * fps)
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
        ret, frame = cap.read()
        if not ret:
            break

        thumb = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (64, 64))
        is_duplicate = False
        if last_saved_thumb is not None:
            mean_diff = float(np.mean(cv2.absdiff(thumb, last_saved_thumb)))
            if mean_diff < diff_threshold and (current_sec - last_saved_sec) < max_gap:
                is_duplicate = True

        if not is_duplicate:
            if not is_technical_visual_frame(frame):
                current_sec += step
                continue
            h, w = frame.shape[:2]
            if w > 1280:
                frame_to_save = cv2.resize(frame, (1280, int(h * (1280 / w))), interpolation=cv2.INTER_AREA)
            else:
                frame_to_save = frame

            # Encode raw frame size (PNG/JPG reference) -> compact WebP Q72 + zlib
            ok_webp, webp_buf = cv2.imencode(
                ".webp", frame_to_save, [cv2.IMWRITE_WEBP_QUALITY, 72]
            )
            if ok_webp:
                raw_bytes = webp_buf.tobytes()
                mime = "image/webp"
                ext = "webp"
            else:
                _, jpg_buf = cv2.imencode(
                    ".jpg", frame_to_save, [cv2.IMWRITE_JPEG_QUALITY, 78]
                )
                raw_bytes = jpg_buf.tobytes()
                mime = "image/jpeg"
                ext = "jpg"

            compressed_blob = zlib.compress(raw_bytes, level=6)
            media = CompressedMedia.objects.create(
                session=session,
                asset_kind="frame",
                filename=f"frame_{int(current_sec)}.{ext}",
                mime_type=mime,
                compression_method="webp_zlib",
                original_size_bytes=frame_to_save.nbytes,
                compressed_size_bytes=len(compressed_blob),
                timestamp_seconds=current_sec,
                data_blob=compressed_blob,
            )

            frames_list.append(
                {
                    "media_id": media.id,
                    "timestamp_seconds": current_sec,
                    "timestamp_formatted": format_seconds(current_sec),
                    "image_path": f"/media/db/{media.id}/",
                }
            )
            last_saved_thumb = thumb
            last_saved_sec = current_sec

        current_sec += step

    cap.release()
    return frames_list
