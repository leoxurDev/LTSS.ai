import os
import re
import cv2
import numpy as np
import requests
import yt_dlp
from typing import Tuple, List, Dict, Any, Optional

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
UPLOAD_DIR = os.path.join(BASE_DIR, "static", "uploads")
FRAMES_DIR = os.path.join(BASE_DIR, "static", "frames")

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(FRAMES_DIR, exist_ok=True)

def sanitize_filename(name: str) -> str:
    return re.sub(r'[^a-zA-Z0-9_\.-]', '_', name)

def format_seconds(seconds: float) -> str:
    mins = int(seconds // 60)
    secs = int(seconds % 60)
    hours = int(mins // 60)
    if hours > 0:
        mins = mins % 60
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"

def extract_gdrive_id(url: str) -> Optional[str]:
    # Match various Google Drive link formats
    patterns = [
        r'/file/d/([a-zA-Z0-9_-]+)',
        r'id=([a-zA-Z0-9_-]+)',
        r'drive\.google\.com/open\?id=([a-zA-Z0-9_-]+)'
    ]
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    return None

def download_from_google_drive(file_id: str, dest_path: str) -> bool:
    session = requests.Session()
    url = "https://docs.google.com/uc?export=download"
    response = session.get(url, params={'id': file_id}, stream=True, timeout=30)
    
    # Handle Google Drive virus scan warning token for large files
    token = None
    for k, v in response.cookies.items():
        if k.startswith('download_warning'):
            token = v
            break
            
    if not token and response.text:
        match = re.search(r'confirm=([0-9A-Za-z_]+)', response.text)
        if match:
            token = match.group(1)
            
    if token:
        params = {'id': file_id, 'confirm': token}
        response = session.get(url, params=params, stream=True, timeout=60)
        
    with open(dest_path, "wb") as f:
        for chunk in response.iter_content(chunk_size=32768):
            if chunk:
                f.write(chunk)
                
    return os.path.exists(dest_path) and os.path.getsize(dest_path) > 1000

def download_video_url(url: str, session_id: int) -> Tuple[str, str, float]:
    """
    Downloads video using yt-dlp with support for YouTube SABR streaming, Android client, and direct URLs.
    Returns: (file_path, filename, duration_seconds)
    """
    out_template = os.path.join(UPLOAD_DIR, f"session_{session_id}_%(title).50s.%(ext)s")
    
    ydl_opts = {
        'format': 'b[ext=mp4]/best[ext=mp4]/bestvideo[ext=mp4]+bestaudio/best',
        'outtmpl': out_template,
        'noplaylist': True,
        'quiet': True,
        'no_warnings': True,
        'nocheckcertificate': True,
        'extractor_args': {
            'youtube': {
                'player_client': ['mweb', 'android', 'web_safari']
            }
        }
    }
    
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filename = ydl.prepare_filename(info)
        # Check if extension changed
        if not os.path.exists(filename):
            base = os.path.splitext(filename)[0]
            for ext in ['.mp4', '.mkv', '.webm', '.m4a', '.mp3']:
                if os.path.exists(base + ext):
                    filename = base + ext
                    break
                    
        duration = float(info.get('duration', 0.0))
        return filename, os.path.basename(filename), duration

def extract_video_frames(
    video_path: str,
    session_id: int,
    candidate_step_seconds: Optional[float] = None,
    diff_threshold: float = 4.0
) -> List[Dict[str, Any]]:
    """
    Extracts high-resolution visual frames using OpenCV with perceptual visual deduplication.
    - Samples multiple candidate frames at high frequency.
    - Computes perceptual image differences (absdiff on downsampled thumbnails).
    - Discards near-identical duplicates (static slides, idle screens, pauses).
    - Ensures key visual transitions (slide changes, terminal outputs, diagrams) are captured cleanly.
    """
    session_frames_dir = os.path.join(FRAMES_DIR, str(session_id))
    os.makedirs(session_frames_dir, exist_ok=True)
    
    # Clean up previous frames in this session directory to avoid stale duplicates
    try:
        for old_file in os.listdir(session_frames_dir):
            if old_file.endswith(('.jpg', '.jpeg', '.png')):
                try:
                    os.remove(os.path.join(session_frames_dir, old_file))
                except Exception:
                    pass
    except Exception:
        pass
    
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return []
        
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    total_frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    duration_seconds = total_frames / fps if fps > 0 else 0
    
    # High-density adaptive candidate sampling
    if candidate_step_seconds is None:
        if duration_seconds < 180:     # < 3 min
            step = 3.0
            max_gap = 25.0
        elif duration_seconds < 900:   # 3 - 15 min
            step = 5.0
            max_gap = 45.0
        elif duration_seconds < 3600:  # 15 - 60 min
            step = 8.0
            max_gap = 60.0
        else:                          # > 1 hour
            step = 15.0
            max_gap = 90.0
    else:
        step = candidate_step_seconds
        max_gap = step * 6.0

    frames_list = []
    current_sec = 0.0
    last_saved_thumb = None
    last_saved_sec = -999.0

    while current_sec < duration_seconds:
        frame_idx = int(current_sec * fps)
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
        ret, frame = cap.read()
        if not ret:
            break

        # Compute a fast 64x64 grayscale perceptual thumbnail for difference evaluation
        thumb = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (64, 64))

        is_duplicate = False
        if last_saved_thumb is not None:
            mean_diff = float(np.mean(cv2.absdiff(thumb, last_saved_thumb)))
            time_since_last = current_sec - last_saved_sec
            # If the screen is visually almost identical and max_gap hasn't elapsed, skip duplicate!
            if mean_diff < diff_threshold and time_since_last < max_gap:
                is_duplicate = True

        if not is_duplicate:
            frame_filename = f"frame_{int(current_sec)}.jpg"
            frame_filepath = os.path.join(session_frames_dir, frame_filename)

            h, w = frame.shape[:2]
            if w > 1280:
                scale = 1280 / w
                frame_to_save = cv2.resize(frame, (1280, int(h * scale)), interpolation=cv2.INTER_AREA)
            else:
                frame_to_save = frame

            cv2.imwrite(frame_filepath, frame_to_save, [cv2.IMWRITE_JPEG_QUALITY, 85])

            relative_path = f"/static/frames/{session_id}/{frame_filename}"
            frames_list.append({
                "timestamp_seconds": current_sec,
                "timestamp_formatted": format_seconds(current_sec),
                "image_path": relative_path,
                "file_path": frame_filepath
            })

            last_saved_thumb = thumb
            last_saved_sec = current_sec

        current_sec += step

    cap.release()
    return frames_list

def get_media_duration_seconds(file_path: str) -> float:
    try:
        cap = cv2.VideoCapture(file_path)
        if cap.isOpened():
            fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
            total_frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
            cap.release()
            return total_frames / fps if fps > 0 else 0.0
    except Exception:
        pass
    return 0.0
