import os
import json
import time
import re
import mimetypes
import requests
from typing import Dict, Any, List, Optional
from app.config import get_setting
from app.services.mermaid_service import sanitize_markdown_mermaid

RECOMMENDED_MODELS = [
    "gemini-flash-lite-latest",
    "gemini-3-flash-preview",
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.1-flash-lite",
    "gemini-3.1-flash-lite-preview",
    "gemini-flash-latest",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemma-4-31b-it"
]

def get_api_key(api_key: Optional[str] = None) -> str:
    key = api_key or get_setting("gemini_api_key")
    if not key:
        raise ValueError("Google Gemini API Key is not configured. Please set it in Settings.")
    return key

def get_file_mime_type(file_path: str) -> str:
    ext = os.path.splitext(file_path)[1].lower()
    mapping = {
        '.mp4': 'video/mp4',
        '.mkv': 'video/mp4',
        '.webm': 'video/webm',
        '.mov': 'video/quicktime',
        '.avi': 'video/x-msvideo',
        '.mp3': 'audio/mp3',
        '.wav': 'audio/wav',
        '.m4a': 'audio/m4a',
        '.aac': 'audio/aac',
        '.flac': 'audio/flac',
        '.ogg': 'audio/ogg'
    }
    return mapping.get(ext, mimetypes.guess_type(file_path)[0] or 'video/mp4')

def upload_media_to_gemini(file_path: str) -> Dict[str, Any]:
    """
    Uploads a video or audio file to Google Gemini File API using direct REST Resumable Upload.
    This avoids the deprecated discovery service completely.
    """
    key = get_api_key()
    file_size = os.path.getsize(file_path)
    mime_type = get_file_mime_type(file_path)
    display_name = os.path.basename(file_path)
    
    print(f"[Gemini REST] Initiating resumable upload for {display_name} ({file_size} bytes, {mime_type})...")
    
    # Step 1: Start resumable session
    headers = {
        'X-Goog-Upload-Protocol': 'resumable',
        'X-Goog-Upload-Command': 'start',
        'X-Goog-Upload-Header-Content-Length': str(file_size),
        'X-Goog-Upload-Header-Content-Type': mime_type,
        'Content-Type': 'application/json'
    }
    start_url = f"https://generativelanguage.googleapis.com/upload/v1beta/files?key={key}"
    r_start = requests.post(start_url, headers=headers, json={'file': {'display_name': display_name}}, timeout=30)
    
    if r_start.status_code != 200:
        raise RuntimeError(f"Failed to initiate file upload: {r_start.status_code} {r_start.text}")
        
    upload_url = r_start.headers.get('X-Goog-Upload-URL')
    if not upload_url:
        raise RuntimeError("No upload URL returned by Google File API.")
        
    # Step 2: Upload binary bytes
    print(f"[Gemini REST] Uploading file bytes...")
    with open(file_path, 'rb') as f:
        upload_headers = {
            'Content-Length': str(file_size),
            'X-Goog-Upload-Offset': '0',
            'X-Goog-Upload-Command': 'upload, finalize'
        }
        r_upload = requests.post(upload_url, headers=upload_headers, data=f, timeout=300)
        
    if r_upload.status_code != 200:
        raise RuntimeError(f"Failed to upload file content: {r_upload.status_code} {r_upload.text}")
        
    file_info = r_upload.json().get('file', {})
    file_name = file_info.get('name')
    file_uri = file_info.get('uri')
    
    print(f"[Gemini REST] Upload complete! File: {file_name}, Initial State: {file_info.get('state')}")
    
    # Step 3: Wait for video/audio processing if needed
    attempts = 0
    while file_info.get('state') == 'PROCESSING' and attempts < 60:
        time.sleep(3)
        attempts += 1
        check_url = f"https://generativelanguage.googleapis.com/v1beta/{file_name}?key={key}"
        r_check = requests.get(check_url, timeout=15)
        if r_check.status_code == 200:
            file_info = r_check.json()
            print(f"[Gemini REST] Processing state: {file_info.get('state')} (attempt {attempts})")
            
    if file_info.get('state') == 'FAILED':
        raise RuntimeError("Video processing failed on Google Gemini servers.")
        
    print(f"[Gemini REST] File ready! URI: {file_uri}")
    return {
        "name": file_name,
        "uri": file_uri,
        "mime_type": mime_type
    }

def call_gemini_rest(
    parts: List[Dict[str, Any]],
    requested_model: Optional[str] = None,
    response_mime_type: Optional[str] = None,
) -> tuple:
    """
    Calls Google Gemini generateContent REST endpoint with automatic model fallback.
    """
    key = get_api_key()
    target = (requested_model or get_setting("gemini_model", "gemini-flash-lite-latest")).strip()
    if not target or "1.5" in target or "2.0" in target:
        target = "gemini-flash-lite-latest"
    fallback_cfg = (get_setting("gemini_fallback_model", "") or "").strip()
    ordered = [target]
    if fallback_cfg and fallback_cfg not in ordered:
        ordered.append(fallback_cfg)
    for m in RECOMMENDED_MODELS:
        if m not in ordered:
            ordered.append(m)
    models_to_try = ordered
    
    gen_cfg: Dict[str, Any] = {
        "maxOutputTokens": 65536,
        "temperature": 0.2,
    }
    if response_mime_type:
        gen_cfg["responseMimeType"] = response_mime_type

    payload = {
        "contents": [
            {
                "parts": parts
            }
        ],
        "generationConfig": gen_cfg,
    }
    
    has_media = any("file_data" in p or "inline_data" in p for p in parts)
    req_timeout = 300 if has_media else 180

    last_error = None
    # Pass 1 tries full fallback chain; if transient 503/timeout exhausts pass 1, Pass 2 retries fast flash models
    passes = [models_to_try, RECOMMENDED_MODELS[:5]]
    for pass_idx, pass_models in enumerate(passes):
        saw_transient = False
        if pass_idx > 0:
            time.sleep(2.5)
        for model_name in pass_models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={key}"
            print(f"[Gemini REST] Calling generateContent with model: {model_name} (pass={pass_idx+1}, timeout={req_timeout}s)...")
            
            try:
                r = requests.post(url, json=payload, timeout=req_timeout)
                if r.status_code == 200:
                    data = r.json()
                    candidates = data.get('candidates', [])
                    if candidates:
                        content_parts = candidates[0].get('content', {}).get('parts', [])
                        if content_parts:
                            text_res = content_parts[0].get('text', '')
                            print(f"[Gemini REST] Generation succeeded with model: {model_name}")
                            return text_res, model_name
                    return "", model_name
                else:
                    err_text = r.text
                    print(f"[Gemini REST] Model {model_name} returned {r.status_code}: {err_text[:120]}")
                    last_error = RuntimeError(f"{r.status_code}: {err_text}")
                    # Fallback for 404 (deprecated), 503 (high demand), 429 (quota/rate limit), 400 (model-specific incompatibility)
                    if r.status_code in [404, 503, 429, 400]:
                        if r.status_code in [503, 429]:
                            saw_transient = True
                        time.sleep(0.5)
                        continue
                    else:
                        raise last_error
            except Exception as e:
                print(f"[Gemini REST] Model {model_name} exception: {e}")
                last_error = e
                saw_transient = True
                time.sleep(0.5)
                continue
        if not saw_transient:
            break
            
    if last_error:
        raise last_error
    raise RuntimeError("All candidate Gemini models failed.")

def list_available_gemini_models(api_key: str) -> List[Dict[str, Any]]:
    """Fetches all generateContent-capable Gemini models for the given API key."""
    if not api_key:
        return [{"name": m, "display_name": m, "speed_hint": "recommended"} for m in RECOMMENDED_MODELS]

    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
    r = requests.get(url, timeout=15)
    if r.status_code != 200:
        raise RuntimeError(f"Failed to list models ({r.status_code}): {r.text[:200]}")

    raw_models = r.json().get("models", [])
    results = []
    seen = set()
    for m in raw_models:
        methods = m.get("supportedGenerationMethods", [])
        if "generateContent" not in methods:
            continue
        name = m.get("name", "").replace("models/", "")
        if not name or name in seen:
            continue
        lower = name.lower()
        # Filter out image-gen, TTS, audio-only, Interactions-only, deprecated 2.5, or paid research/music models
        if any(skip in lower for skip in [
            "-tts", "-image", "banana", "lyria", "robotics",
            "computer-use", "deep-research", "antigravity-preview",
            "gemini-2.5-", "gemini-4-argon"
        ]):
            continue
        seen.add(name)
        results.append({
            "name": name,
            "display_name": m.get("displayName") or name,
            "description": (m.get("description") or "")[:120],
            "is_recommended": name in RECOMMENDED_MODELS,
        })

    # Sort recommended fast models first, then alphabetically
    rec_index = {m: idx for idx, m in enumerate(RECOMMENDED_MODELS)}
    results.sort(key=lambda x: (0 if x["name"] in rec_index else 1, rec_index.get(x["name"], 999), x["name"]))
    return results


def _probe_single_model(api_key: str, model: str, timeout: int = 12) -> Dict[str, Any]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {"contents": [{"parts": [{"text": "Ping. Respond with 'OK'."}]}]}
    t0 = time.time()
    try:
        r = requests.post(url, json=payload, timeout=timeout)
        elapsed_ms = int((time.time() - t0) * 1000)
        if r.status_code == 200:
            data = r.json()
            cands = data.get("candidates", [])
            txt = ""
            if cands:
                parts = cands[0].get("content", {}).get("parts", [])
                if parts:
                    txt = parts[0].get("text", "").strip()
            return {"name": model, "reachable": True, "status": "ok", "latency_ms": elapsed_ms, "reply": txt}
        return {
            "name": model,
            "reachable": False,
            "status": f"http_{r.status_code}",
            "latency_ms": elapsed_ms,
            "error": r.text[:140],
        }
    except Exception as exc:
        elapsed_ms = int((time.time() - t0) * 1000)
        return {
            "name": model,
            "reachable": False,
            "status": "timeout_or_error",
            "latency_ms": elapsed_ms,
            "error": str(exc)[:140],
        }


def test_gemini_connection(api_key: str, model_name: Optional[str] = None) -> Dict[str, Any]:
    """Tests reachability & latency across available Gemini models and returns full live model catalog."""
    try:
        from concurrent.futures import ThreadPoolExecutor

        if not api_key:
            return {"success": False, "error": "Please enter a Gemini API Key first."}

        available = list_available_gemini_models(api_key)
        avail_names = [m["name"] for m in available]

        # Test selected model + prioritized flash/lite/pro candidates in parallel
        probes = []
        target = (model_name or "").strip()
        if target:
            probes.append(target)
        for m in RECOMMENDED_MODELS + avail_names:
            if m not in probes and len(probes) < 10:
                probes.append(m)

        probe_results = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(_probe_single_model, api_key, m, 12) for m in probes]
            for f in futs:
                probe_results.append(f.result())

        probe_map = {p["name"]: p for p in probe_results}
        for item in available:
            p = probe_map.get(item["name"])
            if p:
                item["reachable"] = p["reachable"]
                item["latency_ms"] = p["latency_ms"]
                item["status"] = p["status"]
            else:
                item["reachable"] = None
                item["latency_ms"] = None
                item["status"] = "untested"

        reachable_list = sorted(
            [p for p in probe_results if p["reachable"]],
            key=lambda x: x["latency_ms"],
        )
        if reachable_list:
            fastest = reachable_list[0]
            return {
                "success": True,
                "message": f"Reachable! Fastest model: {fastest['name']} ({fastest['latency_ms']} ms)",
                "model_used": fastest["name"],
                "fastest_model": fastest["name"],
                "fastest_latency_ms": fastest["latency_ms"],
                "models": available,
                "benchmarks": probe_results,
            }

        return {
            "success": False,
            "error": "No tested Gemini models responded within 12s (503 high demand or invalid key).",
            "models": available,
            "benchmarks": probe_results,
        }
    except Exception as e:
        return {"success": False, "error": str(e)}

def repair_and_parse_json_transcript(raw_text: str, default_speaker: str = "SME") -> List[Dict[str, Any]]:
    """
    Robustly parses JSON transcript arrays returned by LLM.
    Handles truncated responses, unclosed braces/brackets, markdown wrappers,
    and extracts all valid segment objects without ever returning raw JSON as spoken text.
    """
    if not raw_text or not raw_text.strip():
        return []

    clean = raw_text.strip()
    if clean.startswith("```json"):
        clean = clean[7:]
    elif clean.startswith("```"):
        clean = clean[3:]
    if clean.endswith("```"):
        clean = clean[:-3]
    clean = clean.strip()

    # Strategy 1: Direct JSON parse
    try:
        data = json.loads(clean)
        if isinstance(data, list) and len(data) > 0 and isinstance(data[0], dict):
            clean_segments = []
            for item in data:
                t = str(item.get("text", "")).strip()
                if t and not (t.startswith("[") and "timestamp_seconds" in t):
                    clean_segments.append(item)
            if clean_segments:
                return clean_segments
    except Exception:
        pass

    # Strategy 2: Truncation recovery - find last closing brace and close array
    last_brace = clean.rfind("}")
    if last_brace != -1:
        first_bracket = clean.find("[")
        if first_bracket != -1:
            candidate = clean[first_bracket:last_brace + 1].strip() + "\n]"
            try:
                data = json.loads(candidate)
                if isinstance(data, list) and len(data) > 0:
                    return data
            except Exception:
                pass

    # Strategy 3: Balanced-brace object scanner
    segments = []
    depth = 0
    start = -1
    for i, ch in enumerate(clean):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start != -1:
                obj_str = clean[start:i+1]
                try:
                    obj = json.loads(obj_str)
                    if isinstance(obj, dict) and "text" in obj:
                        segments.append(obj)
                except Exception:
                    t_m = re.search(r'"text"\s*:\s*"([^"]*)"', obj_str)
                    ts_m = re.search(r'"timestamp_formatted"\s*:\s*"([^"]*)"', obj_str)
                    spk_m = re.search(r'"speaker"\s*:\s*"([^"]*)"', obj_str)
                    vis_m = re.search(r'"visual_summary"\s*:\s*"([^"]*)"', obj_str)
                    if t_m:
                        segments.append({
                            "timestamp_seconds": float(len(segments) * 30),
                            "timestamp_formatted": ts_m.group(1) if ts_m else f"{len(segments)//2:02d}:{(len(segments)%2)*30:02d}",
                            "speaker": spk_m.group(1) if spk_m else default_speaker,
                            "text": t_m.group(1),
                            "visual_summary": vis_m.group(1) if vis_m else ""
                        })
                start = -1

    if segments:
        return segments

    # Strategy 4: Regex capture of "text": "..." fields
    text_matches = re.findall(r'"text"\s*:\s*"([^"]+)"', clean)
    if text_matches:
        for idx, txt in enumerate(text_matches):
            segments.append({
                "timestamp_seconds": float(idx * 30),
                "timestamp_formatted": f"{idx//2:02d}:{(idx%2)*30:02d}",
                "speaker": default_speaker,
                "text": txt.strip(),
                "visual_summary": "Video presentation overview"
            })
        return segments

    # Strategy 5: Clean plain text fallback - strip all JSON syntax keys & characters
    plain = re.sub(r'[\{\}\[\]"]', ' ', clean)
    plain = re.sub(r'\b(timestamp_seconds|timestamp_formatted|speaker|visual_summary|text)\b\s*:', '', plain)
    plain = re.sub(r'\s+', ' ', plain).strip()
    return [{
        "timestamp_seconds": 0.0,
        "timestamp_formatted": "00:00",
        "speaker": default_speaker,
        "text": plain or "Recording walkthrough and dialogue.",
        "visual_summary": "Video presentation overview"
    }]

def _format_ts(seconds: float) -> str:
    sec = max(0, int(round(seconds or 0)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def _sample_evenly(items: List[Dict[str, Any]], max_count: int = 40) -> List[Dict[str, Any]]:
    if not items or len(items) <= max_count:
        return list(items or [])
    step = len(items) / float(max_count)
    return [items[int(i * step)] for i in range(max_count)]


def generate_multimodal_transcript(
    file_path: str,
    sme_name: Optional[str] = None,
    session_name: Optional[str] = None,
    model_name: Optional[str] = None,
    duration_seconds: float = 0.0,
) -> List[Dict[str, Any]]:
    """
    Uploads media to Gemini File API and generates a complete, timestamped,
    strictly source-grounded multimodal transcript covering 00:00 to the end.
    Automatically runs continuation passes if long recordings stop early.
    """
    media_info = upload_media_to_gemini(file_path)
    speaker_label = sme_name or "Speaker"
    duration_hint = (
        f"Total recording duration is approximately {_format_ts(duration_seconds)} ({int(duration_seconds)} seconds). Cover the ENTIRE timeline from 00:00 through {_format_ts(duration_seconds)} without truncating middle or ending sections."
        if duration_seconds > 0
        else "Cover the ENTIRE video from 00:00 through the very end without skipping later topics."
    )

    prompt = f"""
You are a precision multimodal technical transcriber creating an accurate educational & engineering record for session '{session_name or 'Technical Walkthrough'}'.
Speaker / Presenter: {speaker_label}.
{duration_hint}

STRICT ACCURACY & GROUNDING RULES (ZERO HALLUCINATION):
1. Transcribe ONLY what is ACTUALLY spoken, typed on screen, written in code editors/terminals/browser DevTools, or displayed on slides in THIS video.
2. NEVER invent backend frameworks, servers, databases, Express, PostgreSQL, Vault, Kubernetes, CLI flags, or enterprise jargon unless they are explicitly spoken or shown in THIS recording.
3. Preserve the EXACT syntax of every line of code, HTML tag, CSS rule, JavaScript snippet, command, diagram, or slide heading shown on screen inside "text". If code spans multiple lines, format it cleanly inside the segment text.
4. Explain complex moments clearly while staying faithful to the speaker's actual concepts, analogies, and demonstrations—make it readable for both beginners and experienced engineers.
5. Produce chronological segments roughly every 20 to 50 seconds across the FULL duration (beginning, middle, and ending), never stopping partway through.
6. In "visual_summary": concisely describe the concrete technical visual on screen (e.g., "Slide: JavaScript Engine V8 JIT compilation pipeline", "VS Code: index.html adding <script src='app.js'>", "Browser DevTools console output"). If a brief shot is a reaction meme, joke clip, or non-technical cutaway B-roll, explicitly mark "(B-roll / cutaway)".

CRITICAL OUTPUT FORMAT:
Return ONLY a valid JSON array of objects (no markdown backticks or extra text outside JSON):
[
  {{
    "timestamp_seconds": 0.0,
    "timestamp_formatted": "00:00",
    "speaker": "{speaker_label}",
    "text": "Faithful spoken explanation and exact on-screen code/commands shown...",
    "visual_summary": "Specific slide, editor, terminal, or browser visual shown"
  }}
]
"""
    file_part = {
        "file_data": {
            "mime_type": media_info["mime_type"],
            "file_uri": media_info["uri"],
        }
    }
    raw_text, used_model = call_gemini_rest(
        [file_part, {"text": prompt}],
        model_name,
        response_mime_type="application/json",
    )
    segments = repair_and_parse_json_transcript(raw_text, speaker_label)

    # Automatic continuation passes if a long video was cut off early (<72% of duration)
    if duration_seconds >= 90 and segments:
        for _attempt in range(2):
            max_ts = max(float(s.get("timestamp_seconds", 0.0) or 0.0) for s in segments)
            if max_ts <= 0 or max_ts >= duration_seconds * 0.72 or (duration_seconds - max_ts) <= 75:
                break
            cont_prompt = f"""
CONTINUATION REQUIRED: Your previous transcription stopped at timestamp {_format_ts(max_ts)} ({int(max_ts)}s), but the recording continues until {_format_ts(duration_seconds)} ({int(duration_seconds)}s).

Continue transcribing ONLY from timestamp {_format_ts(max_ts)} through the end of the recording at {_format_ts(duration_seconds)}.
- Do NOT repeat segments before {_format_ts(max_ts)}.
- Stay 100% grounded in ONLY what is actually spoken and shown on screen (slides, code, browser, terminal). Zero hallucinated tools or servers.
- Return ONLY a valid JSON array of objects with "timestamp_seconds", "timestamp_formatted", "speaker", "text", and "visual_summary".
"""
            try:
                cont_raw, _ = call_gemini_rest(
                    [file_part, {"text": cont_prompt}],
                    model_name or used_model,
                    response_mime_type="application/json",
                )
                more = repair_and_parse_json_transcript(cont_raw, speaker_label)
                fresh = [
                    s for s in more
                    if float(s.get("timestamp_seconds", 0.0) or 0.0) > max_ts + 2.0
                ]
                if not fresh:
                    break
                segments.extend(fresh)
            except Exception as cont_err:
                print(f"[Transcript Continuation Warning] {cont_err}")
                break

    segments.sort(key=lambda s: float(s.get("timestamp_seconds", 0.0) or 0.0))
    return segments

def generate_system_understanding_document(
    transcript_text: str,
    app_name: str,
    session_name: str,
    sme_name: Optional[str] = None,
    visual_frames: Optional[List[Dict[str, Any]]] = None,
    model_name: Optional[str] = None
) -> str:
    """
    Generates an in-depth, organically structured System Understanding Document (SUD)
    dynamically tailored to the video content, with multiple rich Mermaid diagrams and embedded screenshots.
    """
    frames_context = ""
    if visual_frames:
        frame_items = []
        for f in visual_frames:
            img = f.get("image_path")
            ts = f.get("timestamp_formatted", "00:00")
            vis = f.get("visual_summary", "Video screenshot")
            if img:
                frame_items.append(f"- Screenshot [{ts}]: {img} (Context: {vis})")
        if frame_items:
            frames_context = "AVAILABLE SESSION SCREENSHOTS TO EMBED:\n" + "\n".join(frame_items) + "\n\nCRITICAL INSTRUCTION FOR SCREENSHOTS: Embed the relevant screenshots into the SUD markdown wherever they illustrate the architecture, modules, workflows, or data models using standard markdown: ![Detailed Caption](image_path).\n"

    prompt = f"""
You are a World-Class Enterprise Systems Architect & Principal Software Engineer.
Conduct a DEEP, EXHAUSTIVE TECHNICAL ANALYSIS of the recording for:
- Application / System: {app_name}
- Session Title: {session_name}
- Subject Matter Expert (SME): {sme_name or 'Domain Specialist'}

{frames_context}

CRITICAL ARCHITECTURAL OBJECTIVES:
1. CUSTOM, VIDEO-TAILORED STRUCTURE (NO RIGID OR COOKIE-CUTTER TEMPLATES):
   - You are NOT restricted to any fixed generic template. Do NOT force a generic 1-8 boilerplate outline.
   - Design the document structure dynamically and organically based on the specific technologies, concepts, tools, architectures, and problem spaces demonstrated in this video.
   - For example:
     * If the video covers Cloud Infrastructure / Kubernetes (e.g. AWS EKS, GCP, Terraform): deep dive into Control Plane vs Data Plane, VPC CNI networking, Managed vs Self-managed Node Groups, IAM Roles for Service Accounts (IRSA), Ingress controllers, Helm charts, autoscaling (Karpenter/HPA), and persistent storage (CSI).
     * If the video covers an API, SDK, or Backend Framework: deep dive into interface methods, payloads, connection lifecycle, asynchronous polling vs webhooks, session continuity, auth tokens, caching, database models, and error handling.
     * If the video covers Microservices / Event-Driven Architectures: deep dive into message brokers (Kafka/RabbitMQ), consumer groups, schema registries, dead letter queues, and consistency models.
     * If the video covers DevOps / CI/CD: deep dive into pipeline stages, artifact registries, security scanning, GitOps synchronization, and deployment strategies.

2. MANDATORY RICH MERMAID.JS DIAGRAMS & FLOWCHARTS (INCLUDE AT LEAST 2 TO 4 CUSTOM DIAGRAMS):
   Every diagram MUST directly reflect the architecture, components, and data paths shown or discussed in the video.
   You MUST include:
   - Diagram 1: High-Level System Architecture & Component Topology (`graph TD` or `flowchart LR`).
   - Diagram 2: End-to-End Transaction Lifecycle or Data Flow Sequence (`sequenceDiagram`).
   - Diagram 3: Component State Transition, Pipeline Execution, or Network Ingress Route (`graph TD`, `flowchart TD`, or `stateDiagram-v2`).
   
   *** CRITICAL MERMAID SYNTAX RULES ***:
   - ALWAYS enclose EVERY node text in double quotes inside brackets: `NodeA["Component Name (Details)"] -->|"Transition / Protocol"| NodeB["Target Service: Port"]`.
   - In sequence diagrams, use simple alphanumeric IDs or aliases: `participant C as "Client Application"`.
   - NEVER leave unquoted slashes (/), parentheses (), colons (:), or dashes (-) inside node names or edge labels.

3. EXTREME TECHNICAL DEPTH & GRANULARITY:
   - Provide exhaustive explanations: do not summarize or skim. Cover exact parameter names, CLI options, environment variables, configuration manifests, data formats, and latency/scaling trade-offs.
   - Capture all "tribal knowledge", architectural caveats, unwritten rules, and gotchas mentioned by the SME.

4. EMBED RELEVANT UNIQUE SCREENSHOTS:
   - Whenever an architecture slide, code example, UI dashboard, or diagram appears in the available screenshots, embed it directly into the relevant section using standard markdown: `![Detailed Contextual Caption](image_path)`.

Format the document in rich, beautiful GitHub-flavored Markdown.

---
Session Spoken Dialogue & Context:
{transcript_text}
"""
    parts = [{"text": prompt}]
    sud_content, _ = call_gemini_rest(parts, model_name)
    return sanitize_markdown_mermaid(sud_content.strip())

def format_clean_full_transcript(
    app_name: str,
    session_name: str,
    sme_name: Optional[str],
    sme_email: Optional[str],
    duration: Optional[str],
    transcript_segments: List[Dict[str, Any]],
    frames: Optional[List[Dict[str, Any]]] = None
) -> str:
    """
    Constructs an elegant, cohesive full-length technical transcript without fragmented micro-timestamps.
    Embeds relevant video screenshots at thematic transition points so that the document is clean,
    highly readable, and pleasant to edit in Markdown mode.
    """
    lines = [
        f"# Master Video Transcript: {session_name}\n",
        f"**Application:** {app_name}  ",
        f"**Session:** {session_name}  ",
        f"**Subject Matter Expert (SME):** {sme_name or 'Domain Specialist'} ({sme_email or 'Unassigned'})  ",
        f"**Recording Duration:** {duration or 'Auto-detect'}  \n",
        "---\n",
        "## Technical Transcript & Visual Demonstration\n"
    ]

    # Defense check: Unpack any segments containing raw JSON
    unpacked_segments = []
    for s in transcript_segments:
        txt = str(s.get("text", "")).strip()
        if "timestamp_seconds" in txt and ("[" in txt or "{" in txt):
            extracted = repair_and_parse_json_transcript(txt, sme_name or "Speaker")
            if extracted:
                unpacked_segments.extend(extracted)
                continue
        unpacked_segments.append(s)
    transcript_segments = unpacked_segments

    last_speaker = None
    last_assigned_img = None
    seen_images = set()

    for idx, seg in enumerate(transcript_segments):
        spk = seg.get("speaker") or sme_name or "Speaker"
        txt = seg.get("text", "").strip()
        vis = seg.get("visual_summary", "").strip()
        ts_sec = float(seg.get("timestamp_seconds", 0.0) or 0.0)
        ts_fmt = seg.get("timestamp_formatted") or _format_ts(ts_sec)

        is_cutaway = any(tok in vis.lower() for tok in ("b-roll", "cutaway", "meme", "reaction clip"))

        # Check for visual screen transition
        matched_img = None
        if frames and not is_cutaway:
            candidates = [f for f in frames if abs(f["timestamp_seconds"] - ts_sec) <= 20.0]
            if candidates:
                closest = min(candidates, key=lambda f: abs(f["timestamp_seconds"] - ts_sec))
                if closest["image_path"] != last_assigned_img and closest["image_path"] not in seen_images:
                    matched_img = closest["image_path"]
                    last_assigned_img = matched_img
                    seen_images.add(matched_img)

        # Embed screenshot at the visual transition point with clean caption
        if matched_img:
            caption = vis if vis else f"Visual demonstration - {session_name}"
            lines.append(f"\n![{caption}]({matched_img})\n")
            if vis:
                lines.append(f"> *Demonstration Note: {vis}*\n")

        # Natural chronological dialogue flow preserving exact timestamps
        if spk != last_speaker:
            lines.append(f"\n**[{ts_fmt}] {spk}:**  \n{txt}\n")
            last_speaker = spk
        else:
            lines.append(f"**[{ts_fmt}]** {txt}\n")

    return "\n".join(lines)


def refine_transcript_document(
    app_name: str,
    session_name: str,
    sme_name: Optional[str],
    sme_email: Optional[str],
    duration: Optional[str],
    raw_transcript_md: str,
    frames: Optional[List[Dict[str, Any]]] = None,
    model_name: Optional[str] = None,
) -> str:
    """
    AI editorial pass that transforms a raw spoken transcript into a complete,
    chaptered Layman-to-Expert Master Transcript faithful to every concept,
    code snippet, slide, and relevant DB screenshot from 00:00 to the end.
    """
    frame_list_str = ""
    if frames:
        sampled_frames = _sample_evenly([f for f in frames if f.get("image_path")], max_count=40)
        f_items = [
            f"- [{f.get('timestamp_formatted', '00:00')}] `{f.get('image_path')}` ({f.get('visual_summary', 'Keyframe')})"
            for f in sampled_frames
        ]
        if f_items:
            frame_list_str = "AVAILABLE VERIFIED KEYFRAME IMAGES TO PLACE INLINE (SKIP ANY MEME/CUTAWAY FRAMES):\n" + "\n".join(f_items)

    prompt = f"""
You are a Master Technical Educator & Documentation Architect.
Transform the raw session transcript below into a publication-grade **Master Technical & Learning Transcript** covering the ENTIRE video from `00:00` through the end (`{duration or 'End'}`) so BOTH a complete beginner (layman) and a senior engineer can read it effortlessly and master the topic.

SESSION METADATA:
- Workspace: {app_name}
- Session: {session_name}
- Lead SME: {sme_name or 'Domain Specialist'} ({sme_email or 'N/A'})
- Duration: {duration or 'Auto-detect'}

{frame_list_str}

STRICT GROUNDING & ZERO-HALLUCINATION RULES:
1. STRICT SOURCE FIDELITY: Rely 100% on ONLY the topics, code, slides, tags, tools, and examples actually present in the RAW TRANSCRIPT INPUT. NEVER invent backend APIs, Express, Node.js, PostgreSQL, Docker, Kubernetes, or enterprise pipelines if they are not in the session!
2. COMPLETE CHRONOLOGICAL COVERAGE (`00:00` to End): Organize chronologically into numbered chapters with accurate timestamp spans (`## Chapter 1: Topic Name (00:00 - 02:45)`, `## Chapter 2: ...`), preserving ALL later chapters through the end of `{duration or 'the session'}`.
3. PRESERVE CONCRETE CODE & TEACHING CLARITY (NO VAGUE SUMMARIES): Keep the speaker's actual explanations, examples, analogies, HTML/CSS/JS/Python/CLI code snippets, and slide facts verbatim or clarified—NEVER collapse real examples into generic third-person filler like "The presenter discussed concepts." Format all code/commands cleanly inside fenced code blocks (e.g., ```html, ```css, ```javascript, ```bash).
4. PROGRESSIVE LAYMAN-TO-EXPERT CALLOUTS:
   - Right after each major technical section, add:
     `> **In Plain English (Beginner Takeaway):** <1-3 simple sentences explaining the idea like talking to someone on day 1, with an everyday analogy and zero unexplained jargon>`
   - When deep internals or mechanics appear in the transcript (e.g. engine pipeline, box model, lexical environment, API lifecycle), add:
     `> **Expert Deep-Dive Note:** <exact under-the-hood mechanism explained step-by-step based on the transcript>`
5. CLEAN SCREENSHOT PLACEMENT: Embed ONLY verified `/media/db/<id>/` screenshots from the list above (`![Specific Caption of Code/Slide Shown](/media/db/<id>/)`) that actually match slides, diagrams, code editors, terminals, or browser output—NEVER invent image paths, NEVER repeat an image twice, and NEVER embed cutaway memes/reaction shots. Put images cleanly on their own blank-line-separated paragraph (NOT inside bullet points).

Start directly with `# Master Video Transcript: {session_name}`, clean metadata lines (no raw broken links), and `---`.

RAW TRANSCRIPT INPUT:
{raw_transcript_md[:65000]}
"""
    refined, _ = call_gemini_rest([{"text": prompt}], model_name)
    return sanitize_markdown_mermaid(refined.strip()) if refined and refined.strip() else raw_transcript_md


def extract_relevant_topics_from_sessions(
    workspace_name: str,
    sessions_data: List[Dict[str, Any]],
    model_name: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Scans generated session transcripts in a Workspace and extracts distinct technical topics,
    flagging whether each topic is technically relevant to the Workspace so off-topic videos/chatter
    can be filtered out before synthesizing a Technical Understanding Document (TUD).
    """
    summaries = []
    per_sess_limit = max(6000, 32000 // max(len(sessions_data), 1))
    for s in sessions_data:
        name = s.get("name", "Session")
        raw_txt = s.get("transcript_content") or s.get("transcript") or s.get("sop_content") or ""
        txt = raw_txt[:per_sess_limit]
        if txt.strip():
            summaries.append(f"=== SESSION: {name} ===\n{txt}")

    if not summaries:
        return []

    combined = "\n\n".join(summaries)
    prompt = f"""
You are a Technical Curriculum & Architecture Analyst reviewing video transcripts in the Workspace "{workspace_name}".
Extract the distinct technical topics taught across these sessions (from 00:00 through the end of every session) so the user can choose ONLY relevant topics to include in the Technical Understanding Document (TUD).

Return ONLY a valid JSON array of objects (5 to 14 topics max) with this exact schema:
[
  {{
    "topic": "Short, clear technical topic title (3-7 words)",
    "description": "One-sentence plain-English summary of what was taught or demonstrated",
    "relevant": true,
    "sessions": ["Session Name 1"]
  }}
]

Rules:
- Stay strictly grounded in what actually appears in the transcripts—NEVER invent unrelated tools or backend systems.
- Set "relevant": true ONLY if the topic is genuinely educational/technical/operational for "{workspace_name}".
- Set "relevant": false if the content is off-topic (e.g., music video lyrics, casual small talk, unrelated entertainment clip).
- Output pure JSON array only, no markdown fences or extra commentary.

TRANSCRIPTS TO ANALYZE:
{combined}
"""
    try:
        raw_text, _ = call_gemini_rest(
            [{"text": prompt}],
            model_name,
            response_mime_type="application/json",
        )
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r'^```(?:json)?\s*', '', cleaned)
            cleaned = re.sub(r'\s*```$', '', cleaned)
        parsed = None
        try:
            direct = json.loads(cleaned)
            if isinstance(direct, list):
                parsed = direct
            elif isinstance(direct, dict):
                for key in ("topics", "items", "data", "relevant_topics"):
                    if isinstance(direct.get(key), list):
                        parsed = direct[key]
                        break
        except Exception:
            parsed = None

        if parsed is None:
            match = re.search(r'\[[\s\S]*\]', cleaned)
            if match:
                parsed = json.loads(match.group(0))

        if isinstance(parsed, list):
            topics = []
            for item in parsed:
                if isinstance(item, dict) and item.get("topic"):
                    topics.append({
                        "topic": str(item.get("topic")).strip(),
                        "description": str(item.get("description", "")).strip(),
                        "relevant": bool(item.get("relevant", True)),
                        "sessions": item.get("sessions", []) if isinstance(item.get("sessions"), list) else []
                    })
            if topics:
                return topics
    except Exception as e:
        print(f"[Topic Extraction Fallback] Gemini topic scan failed: {e}")

    # Deterministic fallback from markdown headings & session names
    fallback_topics = []
    for s in sessions_data:
        s_name = s.get("name", "Session")
        txt = s.get("transcript_content") or s.get("transcript") or s.get("sop_content") or ""
        headings = re.findall(r'^#{2,3}\s+(.+)$', txt, re.MULTILINE)
        filtered_headings = [
            h.strip() for h in headings
            if h.strip() and not any(
                skip in h.lower() for skip in ("technical transcript", "master video transcript", "metadata")
            )
        ]
        if filtered_headings:
            for h in filtered_headings[:4]:
                fallback_topics.append({
                    "topic": h,
                    "description": f"Section extracted from {s_name}",
                    "relevant": True,
                    "sessions": [s_name]
                })
        else:
            fallback_topics.append({
                "topic": s_name,
                "description": f"Transcript walkthrough from {s_name}",
                "relevant": True,
                "sessions": [s_name]
            })
    return fallback_topics


def generate_application_system_understanding_document(
    app_name: str,
    app_description: Optional[str],
    selected_sessions: List[Dict[str, Any]],
    focus_topics: Optional[str] = None,
    sme_lead: Optional[str] = None,
    model_name: Optional[str] = None
) -> str:
    """
    Synthesizes an exhaustive, strictly source-grounded, Layman-to-Expert Technical Understanding Book (TUD)
    tailored organically to the actual topics covered in the workspace transcripts and SOPs.
    """
    sessions_context = []
    all_screenshots = []
    num_sess = max(len(selected_sessions), 1)
    trans_cap = max(10000, 42000 // num_sess)
    sop_cap = max(8000, 26000 // num_sess)

    for s in selected_sessions:
        s_title = s.get("name", "Session")
        s_sme = s.get("sme_name", "SME")
        s_trans = s.get("transcript_content", "")
        s_sop = s.get("sop_content", "")
        s_imgs = s.get("visual_screenshots", [])

        sec_text = [f"### Session: {s_title} (Instructor / SME: {s_sme})"]
        if s_trans:
            sec_text.append(f"**Session Transcript & Concepts Covered:**\n{s_trans[:trans_cap]}")
        if s_sop:
            sec_text.append(f"**Session Practical SOP / Guide:**\n{s_sop[:sop_cap]}")
        sessions_context.append("\n\n".join(sec_text))

        for img in s_imgs:
            if img.get("image_path") and not any(x["image_path"] == img["image_path"] for x in all_screenshots):
                all_screenshots.append(img)

    context_str = "\n\n---\n\n".join(sessions_context)

    screenshots_str = ""
    if all_screenshots:
        sampled_imgs = _sample_evenly(all_screenshots, max_count=36)
        s_lines = [
            f"- Screenshot [{x.get('timestamp_formatted', '00:00')}]: {x['image_path']} (Context: {x.get('visual_summary', 'Technical slide or demonstration')})"
            for x in sampled_imgs
        ]
        screenshots_str = (
            "AVAILABLE VERIFIED VISUAL SCREENSHOTS FROM SESSIONS (SKIP ANY B-ROLL/MEMES):\n"
            + "\n".join(s_lines)
            + "\n\nIMAGE FORMATTING RULE: Embed relevant non-meme screenshots on their OWN blank-line-separated paragraph using `![Descriptive Caption](image_path)`. NEVER place image markdown inside bullet lists or tables.\n"
        )

    if focus_topics and focus_topics.strip():
        topics_instruction = f"""
STRICT RELEVANT TOPIC FILTERING & DOMAIN GROUNDING (NON-NEGOTIABLE):
The user selected ONLY these relevant topics to teach in this Technical Understanding Book (TUD):
>>> {focus_topics.strip()} <<<

MANDATORY GROUNDING RULES:
1. ZERO HALLUCINATION: Teach ONLY the actual languages, technologies, tools, workflows, and systems covered in these selected topics and source transcripts/SOPs. NEVER invent unrelated servers, databases, Express, Node.js, PostgreSQL, Vault, Kubernetes, CI/CD, RBAC, or P1 SLAs unless they are explicitly taught in the source material!
2. EXCLUDE OFF-TOPIC NOISE: Ignore any off-topic segments or unselected subjects even if present in transcripts.
"""
    else:
        topics_instruction = f"""
STRICT DOMAIN GROUNDING (NON-NEGOTIABLE):
Teach ONLY the actual languages, technologies, concepts, tools, and workflows present in the source transcripts and SOPs for "{app_name}". NEVER invent backend frameworks, databases, servers, Vault, Kubernetes, CI/CD, or enterprise boilerplate that do not exist in the provided source material.
"""

    mermaid_rules = """
*** STRICT MERMAID SYNTAX RULES ***:
- ALWAYS enclose EVERY node text in double quotes inside brackets: `NodeA["Browser Reads HTML"] -->|"Builds"| NodeB["DOM Tree"]`.
- For subgraphs, ALWAYS give an alphanumeric ID followed by quoted title: `subgraph SG_Flow["How It Works"]`.
- In `sequenceDiagram`, ONLY use valid arrows `->`, `-->`, `->>`, `-->>` (never triple dashes `--->`).
- Never leave unquoted slashes (/), parentheses (), colons (:), or dashes (-) inside node names or edge labels.
"""

    pedagogical_pillars = """
CORE TEACHING STANDARD — LAYMAN TO EXPERT PROGRESSION:
Write so clearly and thoroughly that a complete beginner ("layman") with zero prior background understands every single concept from page 1, AND an experienced practitioner gains deep expert mastery.
For EVERY major topic / technology / workflow taught in the sessions, organize your explanation cleanly across 3 progressive layers:
1. **In Plain English (Beginner Intuition & Real-World Analogy)**: Explain *what it is* and *why it exists* using everyday analogies before introducing technical jargon. Define every technical term the first time it appears.
2. **How It Works Step-by-Step (Annotated Examples & Visuals)**: Show exact code, tags, commands, configurations, or step sequences from the sessions; break down EVERY important line in plain language; trace what happens step-by-step from input to final result; pair with helpful Mermaid diagrams and verified screenshots.
3. **Becoming an Expert (Under-the-Hood Mechanics, Common Mistakes & Best Practices)**: Explain internal engine/system behavior as grounded in the domain (e.g., browser parsing/DOM/CSSOM, CSS specificity/cascade, JS execution context/hoisting/V8 JIT, or whatever real system the videos cover), highlight classic traps beginners hit and how pros avoid them.
"""

    part1_prompt = f"""
You are a World-Class Technical Educator & Principal Subject Matter Author (famous for turning complex engineering topics into crystal-clear "Layman-to-Expert" books).
Author **PART I (Title, Overview, Clean Table of Contents, Foundations, and First Half of Core Technical Chapters)** of a complete, self-contained **Technical Understanding Reference Book ("Small Book")** for:
- Workspace: {app_name}
- Scope & Purpose: {app_description or 'Complete Layman-to-Expert Technical Mastery Guide'}
- Lead Instructor / SME: {sme_lead or 'Subject Matter Expert'}
- Sessions Covered ({len(selected_sessions)}): {', '.join(s.get('name', 'Session') for s in selected_sessions)}

{screenshots_str}
{topics_instruction}
{pedagogical_pillars}
{mermaid_rules}

PART I STRUCTURE REQUIREMENTS:
1. Start directly with `# Technical Understanding Document (TUD): {app_name}`.
2. Include a compact **Book Overview & Guide Table** (Workspace, Covered Sessions, Target Audience: "Complete Beginners -> Senior Engineers", Prerequisites: only what is truly needed).
3. Include a **Complete Book Map (Plaintext Table of Contents — DO NOT use `#anchor` links and DO NOT write "Forthcoming in Part II")** listing the organic chapters for Part I and Part II tailored strictly to the ACTUAL topics in this workspace.
4. **DO NOT use a rigid generic SRE/DevOps chapter template.** Design organic chapter titles reflecting what the videos actually teach (for example, if the videos teach HTML, CSS, and JavaScript, Part I covers How the Web & Browsers Work + Complete HTML Deep Dive + Starting CSS / Cascade; or if they teach Kubernetes/Python/APIs, structure chapters organically around those exact subjects).
5. Include clean, intuitive Mermaid `flowchart TD` or `mindmap` diagrams showing how the foundational pieces fit together (with EVERY concept explained simply right below the diagram).
6. End Part I cleanly at the end of its last chapter without trailing placeholder notices.

SOURCE SESSION TRANSCRIPTS & SOPs:
{context_str}
"""
    part1_md, used_model = call_gemini_rest([{"text": part1_prompt}], model_name)
    part1_md = sanitize_markdown_mermaid(part1_md.strip())
    part1_headings_outline = "\n".join(re.findall(r'^#{1,2}\s+.+$', part1_md, re.MULTILINE)[:20])

    part2_prompt = f"""
You are continuing the **Layman-to-Expert Technical Understanding Book** for Workspace "{app_name}".
Part I has already covered the Book Overview, Complete Book Map, Foundations, and initial topic chapters.
Now author **PART II (All Remaining Session Topics + End-to-End Integration, Debugging Guide, Reference Cheatsheet & Practice Labs)** in full depth, continuing chapter numbering seamlessly from Part I without repeating Part I content.

PART I HEADINGS ALREADY WRITTEN (continue numbering cleanly after these):
{part1_headings_outline}

{screenshots_str}
{topics_instruction}
{pedagogical_pillars}
{mermaid_rules}

PART II REQUIRED ORGANIC SECTIONS (100% GROUNDED IN THE WORKSPACE DOMAIN):
1. **Remaining Topic Chapters**: Deeply teach EVERY remaining session and technical concept not yet finished in Part I using the exact 3-layer progression (Plain-English Intuition -> Annotated Step-by-Step Code & Mechanics -> Expert Internals & Best Practices). Include custom Mermaid diagrams (`sequenceDiagram`, `flowchart TD`, or `stateDiagram-v2`) and verified screenshots where helpful.
2. **Putting It All Together (End-to-End Integration Workflow)**: Show with a concrete end-to-end walkthrough and `flowchart TD` diagram how all topics/sessions in "{app_name}" connect together in a real working project—strictly using ONLY technologies covered in the workspace!
3. **Debugging, Common Mistakes & Troubleshooting Playbook**: Include a `graph TD` troubleshooting decision tree + Markdown table (`Symptom / What Went Wrong` | `Why It Happens (Plain English)` | `How to Inspect & Fix It`) grounded strictly in realistic issues for these exact technologies.
4. **Master Reference Cheatsheet & Plain-English-to-Expert Glossary**: Structured quick-reference syntax/concept tables + clear glossary defining key terms in both everyday words and technical precision.
5. **Guided Practice Exercises (Beginner -> Intermediate -> Expert)**: 3–6 hands-on mini-tasks grounded in the video topics so readers can verify their mastery.

SOURCE SESSION TRANSCRIPTS & SOPs:
{context_str}
"""
    try:
        part2_md, _ = call_gemini_rest([{"text": part2_prompt}], used_model or model_name)
        if part2_md and part2_md.strip():
            combined = part1_md + "\n\n---\n\n" + sanitize_markdown_mermaid(part2_md.strip())
            return sanitize_markdown_mermaid(combined)
    except Exception as e2:
        print(f"[TUD Part II Note] Returning Part I after Part II exception: {e2}")

    return part1_md


def generate_standard_operating_procedure(
    transcript_text: str,
    app_name: str,
    session_name: str,
    sme_name: Optional[str] = None,
    visual_frames: Optional[List[Dict[str, Any]]] = None,
    model_name: Optional[str] = None
) -> str:
    """
    Generates an actionable, beginner-accessible yet technically exhaustive SOP / Practical Playbook
    strictly grounded in the video transcript, avoiding fake enterprise/DevOps boilerplate.
    """
    frames_context = ""
    if visual_frames:
        sampled_frames = _sample_evenly([f for f in visual_frames if f.get("image_path")], max_count=28)
        frame_items = [
            f"- Frame [{f.get('timestamp_formatted', '00:00')}]: {f.get('image_path')} ({f.get('visual_summary', 'Step screen')})"
            for f in sampled_frames
        ]
        if frame_items:
            frames_context = (
                "AVAILABLE VERIFIED SCREENSHOTS FROM VIDEO (SKIP ANY MEMES/B-ROLL):\n"
                + "\n".join(frame_items)
                + "\n\nIMAGE PLACEMENT RULE: Embed matching technical screenshots on their OWN blank-line-separated paragraph (`![Clear Description of What Screen Shows](/media/db/<id>/)`). NEVER put image markdown inside bullet items or tables.\n"
            )

    prompt = f"""
You are a Master Technical Educator & Senior Practitioner writing an actionable **Standard Operating Procedure (SOP) & Practical Implementation Guide** for:
- Workspace: {app_name}
- Session / Topic: {session_name}
- Author / SME: {sme_name or 'Subject Matter Expert'}

{frames_context}

CRITICAL GROUNDING & ANTI-BOILERPLATE RULES (READ CAREFULLY):
1. ZERO HALLUCINATED INFRASTRUCTURE: Base 100% of tools, files, commands, code, prerequisites, checks, and fixes on what is ACTUALLY taught in the video transcript below.
   - If the video is a frontend tutorial (HTML/CSS/JS), software setup, data lesson, or API walkthrough: DO NOT invent fake enterprise Git workflows (`git checkout HEAD~1`), fake workspace paths (`/workspace/...`), fake CDN purges, fake P1-30m SLAs, databases, or Vault secrets unless those exact things are in the video!
2. DUAL-AUDIENCE CLARITY (LAYMAN TO EXPERT):
   - Every section must be crystal-clear for a complete beginner (plain-English "Why We Do This", everyday analogies, zero unexplained jargon, line-by-line explanation of code/settings) AND deeply valuable for an experienced engineer (exact syntax, mental models, edge cases, best practices, verification checks).
3. FULL TIMELINE COVERAGE: Cover EVERY topic, concept, example, and demo from `00:00` through the final timestamp in the transcript—never stop partway through!

RECOMMENDED SOP STRUCTURE (ADAPT SECTION DETAILS ORGANICALLY TO THE VIDEO TOPIC):
# Standard Operating Procedure: {session_name}

## 1. Purpose, Plain-English Summary & Document Overview
- Explain in 2–3 jargon-free sentences what this guide helps the reader understand and do, plus a clean metadata table (`Workspace`, `Session`, `SME / Instructor`, `Audience: Beginners to Experienced Engineers`, `Scope`).

## 2. Visual Workflow & Concept Map
Include a valid `flowchart TD` Mermaid diagram (using `subgraph SG_...["..."]` and quoted node labels `"..."`) mapping the real logical progression or execution steps shown in the video. Explain the flow briefly in plain English right underneath.

## 3. Prerequisites & Tools Actually Used
Compact Markdown table listing ONLY the tools, editors, browsers, extensions, runtimes, or accounts actually used or shown in this recording (plus how a beginner opens/prepares them).

## 4. Complete Step-by-Step Guide & Technical Deep Dive (00:00 to End)
Break the ENTIRE video chronologically into clear sequential steps (`### Step 1: ...`, `### Step 2: ...`, continuing cleanly through EVERY topic covered in the video!).
For EACH step include:
- **In Plain English (Why This Matters):** Simple explanation or analogy so a layman grasps the goal immediately.
- **What To Do / Exact Code & Syntax:** Copyable code snippet, command, configuration, or click sequence faithfully reflecting the video, with line-by-line plain-English notes explaining every important keyword, tag, selector, or rule.
- **What You Should See (Verification Check):** Concrete check (browser preview, DevTools inspect, console output, terminal output, or UI state) proving the step worked.
- **Common Mistake & Quick Fix**
- Embed a matching non-meme screenshot on its own line below the step when one exists.

## 5. Under-the-Hood Concepts, Best Practices & Anti-Patterns
Summarize the deeper technical rules, pros/cons, and expert takeaways taught in the video in a clean table (`Concept / Pattern` | `When & Why to Use It` | `Avoid This Pitfall`).

## 6. End-to-End Verification Checklist & Practice Task
Actionable checklist confirming everything taught works end-to-end, plus one practical mini-check the reader can try themselves.

## 7. Grounded Troubleshooting & Undo / Recovery Guide
- Include a crisp `graph TD` decision flowchart for real mistakes learners/engineers encounter on this topic.
- Include a Markdown table (`What Went Wrong` | `Why It Happened (Plain English)` | `How to Inspect & Fix / Undo It`) grounded strictly in the actual tools/language covered.

*** STRICT MERMAID SYNTAX RULES ***:
- ALWAYS enclose EVERY node label in double quotes: `S1["Step 1: Create File"] --> Check1{{"Works as Expected?"}}`.
- Edge labels quoted: `Check1 -->|"Yes"| S2["Next Step"]`.
- Subgraphs always use alphanumeric IDs: `subgraph SG_Step1["Phase 1: Basics"]`.

---
COMPLETE VIDEO TRANSCRIPT (COVER EVERY CONCEPT FROM START TO END):
{transcript_text[:55000]}
"""
    parts = [{"text": prompt}]
    sop_content, _ = call_gemini_rest(parts, model_name)
    return sanitize_markdown_mermaid(sop_content.strip())

def get_sample_demo_data(app_name: str, session_name: str, sme_name: str) -> Dict[str, Any]:
    """
    Provides rich sample data for instant demonstration and verification.
    """
    sme = sme_name or "Alex Vance (Lead Architect)"
    transcript_segments = [
        {
            "timestamp_seconds": 15.0,
            "timestamp_formatted": "00:15",
            "speaker": sme,
            "text": f"Hello everyone and welcome to the knowledge transfer session for {app_name}. Today we will go through the end-to-end architecture, transaction lifecycle, and operational runbooks for {session_name}.",
            "visual_summary": f"Title Slide: {app_name} Technical Architecture & Operational Walkthrough"
        },
        {
            "timestamp_seconds": 65.0,
            "timestamp_formatted": "01:05",
            "speaker": sme,
            "text": "Looking at the high-level diagram, client requests enter through Cloudflare into our AWS Application Load Balancer, which forwards traffic to our Kong API Gateway cluster running on Kubernetes.",
            "visual_summary": "Architecture Diagram: Cloudflare WAF -> AWS ALB -> Kong API Gateway -> EKS Microservices"
        },
        {
            "timestamp_seconds": 135.0,
            "timestamp_formatted": "02:15",
            "speaker": sme,
            "text": "For session management and caching, we utilize a multi-node Redis cluster with sentinel failover. All relational state lives in PostgreSQL with read-replicas in each availability zone.",
            "visual_summary": "Database Schema & Topology: Redis Sentinel Cluster and AWS Aurora PostgreSQL"
        },
        {
            "timestamp_seconds": 210.0,
            "timestamp_formatted": "03:30",
            "speaker": "Engineer 1",
            "text": "What happens if the asynchronous event queue backs up during high volume processing?",
            "visual_summary": "Terminal log showing RabbitMQ consumer queue metrics and dead-letter queue routing"
        },
        {
            "timestamp_seconds": 245.0,
            "timestamp_formatted": "04:05",
            "speaker": sme,
            "text": "Great question. We have an exponential backoff retry mechanism with 3 attempts. If all 3 fail, messages are diverted to the Dead Letter Queue (DLQ) and an alert triggers in PagerDuty.",
            "visual_summary": "Flowchart: Message Retry Policy (3x retry, 500ms jitter) -> DLQ -> PagerDuty webhook"
        },
        {
            "timestamp_seconds": 320.0,
            "timestamp_formatted": "05:20",
            "speaker": sme,
            "text": "Now let's switch to the standard operating procedure for rotating API keys and restarting worker pods during maintenance windows.",
            "visual_summary": "Terminal demo: executing kubectl rollout restart deployment/order-processor"
        }
    ]
    
    sud_content = f"""# System Understanding Document (SUD): {app_name}

## 1. Executive Summary & Purpose
The **{app_name}** is the primary transaction orchestration platform responsible for high-throughput request processing, customer entitlement verification, and state synchronization across legacy banking backends.

- **Primary SME:** {sme}
- **Session Reference:** {session_name}
- **Document Status:** Draft (Pending SME Sign-off)

---

## 2. System Architecture & High-Level Design
The platform is deployed across multiple AWS Availability Zones using Amazon Elastic Kubernetes Service (EKS) and Aurora PostgreSQL.

```mermaid
graph TD
    Client["Web / Mobile Client"] --> WAF["Cloudflare WAF / CDN"]
    WAF --> ALB["AWS Application Load Balancer"]
    ALB --> Gateway["Kong API Gateway"]
    Gateway --> Auth["Auth0 / OIDC Service"]
    Gateway --> CoreAPI["Core Business Service (Go/FastAPI)"]
    CoreAPI --> Cache["Redis Sentinel Cluster"]
    CoreAPI --> DB[("Aurora PostgreSQL Multi-AZ")]
    CoreAPI --> Queue["RabbitMQ / Kafka Event Bus"]
    Queue --> Worker["Async Background Worker"]
    Worker --> Legacy[("Legacy Core Banking System")]
```

---

## 3. Core Functional Modules & Component Deep Dive

| Component | Technology | Primary Function | Failure Mode / Redundancy |
| :--- | :--- | :--- | :--- |
| **API Gateway** | Kong 3.4 | Rate limiting, JWT validation, SSL termination | 3 Pods distributed across AZs |
| **Transaction Core** | FastAPI / Python 3.11 | Financial transaction validation and settlement | Horizontal Pod Autoscaler (HPA 3-15) |
| **State Cache** | Redis 7.2 | Distributed session caching & idempotency keys | Multi-node with automatic sentinel failover |
| **Event Bus** | RabbitMQ 3.12 | Asynchronous job dispatch and notifications | Clustered with Quorum Queues |

---

## 4. Data Flow & Transaction Lifecycle

```mermaid
sequenceDiagram
    autonumber
    actor User as Client User
    participant GW as Kong Gateway
    participant Core as Core Service
    participant Cache as Redis
    participant DB as Postgres DB
    participant Queue as RabbitMQ
    
    User->>GW: POST /api/v1/transaction (Bearer Token)
    GW->>GW: Validate JWT & Rate Limits
    GW->>Core: Forward Authorized Request
    Core->>Cache: Check Idempotency Key
    alt Idempotency Match
        Cache-->>Core: Cached Response
        Core-->>User: 200 OK (Duplicate Ignored)
    else New Request
        Core->>DB: Begin Transaction & Write Ledger Entry
        Core->>Queue: Publish Asynchronous Settlement Event
        DB-->>Core: Commit Success
        Core->>Cache: Save Idempotency Key (TTL 24h)
        Core-->>User: 201 Created (Transaction ID)
    end
```

---

## 5. Security, Authentication & Configuration
1. **Authentication:** All client requests require an OAuth 2.0 Bearer JWT issued by enterprise IdP.
2. **Internal Communication:** Mutual TLS (mTLS) enforced across all internal services via Istio Service Mesh.
3. **Secrets Management:** AWS Secrets Manager synced to Kubernetes Secrets via External Secrets Operator.

---

## 6. Operational Nuances & Tribal Knowledge
- **Dead Letter Queue (DLQ):** Unprocessed events after 3 retries automatically route to `core.transactions.dlq`.
- **Database Connection Spikes:** During month-end batch processing, ensure the connection pool size on PgBouncer is increased from 100 to 250.
- **Idempotency Window:** All POST mutation calls require header `X-Idempotency-Key` with a minimum 24-hour retention window.

---

## 7. Knowledge Transfer Sign-Off
- Prepared by: Automated Multimodal Ingestion Pipeline
- Reviewed by: {sme}
- Review Status: Pending Initial Sign-off
"""

    sop_content = f"""# Standard Operating Procedure (SOP): {session_name} ({app_name})

## 1. Objective & Scope
This Standard Operating Procedure (SOP) defines the verified operational protocol for handling service maintenance, worker pod rollouts, and disaster recovery failover for **{app_name}**.

- **Applies to:** Site Reliability Engineers, DevOps, Application Support
- **Governing SME:** {sme}

---

## 2. Prerequisites & Access Requirements
Before executing any steps in this procedure, ensure you have:
1. Active VPN connection to the Enterprise Production VPC.
2. `kubectl` CLI configured with role `arn:aws:iam::123456789012:role/ProductionSRE`.
3. Read/Write access to AWS CloudWatch dashboards for `{app_name}`.

---

## 3. Procedural Execution Workflow & Decision Trees

### Operational Workflow Flowchart
```mermaid
flowchart TD
    Start(["Start Maintenance Runbook"]) --> PreCheck["Step 1: Validate Cluster & Pod Health"]
    PreCheck --> HealthCheck{"All Pods Running & Healthy?"}
    HealthCheck -->|"Yes"| ExecRestart["Step 2: Initiate Graceful Worker Restart"]
    HealthCheck -->|"No"| Triage["Trigger Diagnostic Logs & Halt Rollout"]
    ExecRestart --> MonitorRollout["Monitor Rollout Progression (kubectl rollout status)"]
    MonitorRollout --> VerifyProbe["Step 3: Synthetic Health Probe (/healthz)"]
    VerifyProbe --> Success{"HTTP 200 OK?"}
    Success -->|"Yes"| Done(["Complete & Record Maintenance Sign-Off"])
    Success -->|"No / Errors > 1%"| Rollback["Step 4: Execute Emergency Rollback"]
    Rollback --> Escalate["Trigger PagerDuty SME Escalation"]
```

### Incident Triaging & Remediation Decision Tree
```mermaid
graph TD
    Alert["Alert: Worker Pod Degraded or CrashLoopBackOff"] --> CheckLogs["Inspect kubectl logs & describe pod"]
    CheckLogs --> Reason{"Identified Failure Mode"}
    Reason -->|"OOMKilled / Memory Peak"| BumpMem["Adjust memory request/limit in values.yaml & restart"]
    Reason -->|"DB Connection Pool Exhausted"| CheckConn["Verify Aurora PostgreSQL connections & drain idle pools"]
    Reason -->|"Configuration Secret Missing"| RefreshSecret["Sync AWS Secrets Manager via ExternalSecrets"]
    Reason -->|"Unrecoverable Code Panic"| UndoRoll["Execute Rollback (kubectl rollout undo)"]
```

---

## 4. Step-by-Step Procedure Execution

### Step 3.1: Pre-Maintenance Verification
Check current pod health and queue backlog:
```bash
# Verify active pods in production namespace
kubectl get pods -n prod-{app_name.lower().replace(' ', '-')} -o wide

# Check RabbitMQ queue depth
rabbitmqadmin list queues name messages messages_ready messages_unacknowledged
```
*Expected Result:* All pods report `Running` status with zero restarts in the last 2 hours.

### Step 3.2: Initiating Graceful Worker Restart
To reload updated configuration or restart stalled worker threads:
```bash
kubectl rollout restart deployment/worker-processor -n prod-{app_name.lower().replace(' ', '-')}
```

Monitor rollout progression:
```bash
kubectl rollout status deployment/worker-processor -n prod-{app_name.lower().replace(' ', '-')}
```
*Expected Result:* Old pods terminate cleanly only after completing in-flight transactions.

### Step 3.3: Post-Restart Verification
Run the synthetic health probe:
```bash
curl -I https://api.{app_name.lower().replace(' ', '')}.internal/healthz
```
*Expected Result:* Returns `HTTP/1.1 200 OK` with JSON payload `{{"status": "UP", "database": "connected", "cache": "ready"}}`.

---

## 4. Rollback & Contingency Plan
If error rates on the API gateway exceed 1% following the rollout:
```bash
# Undo deployment to previous known healthy revision
kubectl rollout undo deployment/worker-processor -n prod-{app_name.lower().replace(' ', '-')}
```
Notify the on-call engineer and trigger a PagerDuty escalation if pods do not stabilize within 5 minutes.

---

## 5. Escalation Contacts
- **Primary SME:** {sme} (PagerDuty Schedule: Primary On-Call)
- **Secondary Lead:** Cloud Infrastructure Operations Team
"""

    return {
        "transcript_segments": transcript_segments,
        "sud_content": sud_content,
        "sop_content": sop_content
    }


def parse_copilot_json_response(raw_text: str) -> Dict[str, Any]:
    """
    Parses and extracts structured Copilot response from Gemini output.
    Safely handles markdown json codeblocks, partial JSON, or raw markdown fallback.
    """
    clean = raw_text.strip()
    if clean.startswith("```json"):
        clean = clean[7:]
    elif clean.startswith("```"):
        clean = clean[3:]
    if clean.endswith("```"):
        clean = clean[:-3]
    clean = clean.strip()

    try:
        data = json.loads(clean)
        if isinstance(data, dict) and "updated_content" in data:
            return {
                "agent_response": str(data.get("agent_response", "I have updated the document according to your request.")).strip(),
                "change_summary": str(data.get("change_summary", "Applied requested modifications.")).strip(),
                "updated_content": str(data.get("updated_content", "")).strip()
            }
    except Exception:
        pass

    # Regex extraction fallback for JSON-like string
    m_resp = re.search(r'"agent_response"\s*:\s*"([^"]*)"', clean)
    m_sum = re.search(r'"change_summary"\s*:\s*"([^"]*)"', clean)
    m_content = re.search(r'"updated_content"\s*:\s*"([\s\S]*)"\s*\}', clean)
    if m_content:
        return {
            "agent_response": m_resp.group(1) if m_resp else "I have updated the document according to your request.",
            "change_summary": m_sum.group(1) if m_sum else "Applied requested modifications.",
            "updated_content": m_content.group(1).replace('\\"', '"').replace('\\n', '\n')
        }

    # Fallback: if Gemini returned the raw markdown document directly
    return {
        "agent_response": "I have updated the document with your requested changes.",
        "change_summary": "Updated document based on user instructions.",
        "updated_content": raw_text.strip()
    }


def copilot_agent_edit(
    doc_title: str,
    doc_type: str,
    current_content: str,
    user_instruction: str,
    context_info: Optional[Dict[str, Any]] = None,
    chat_history: Optional[List[Dict[str, str]]] = None,
    model_name: Optional[str] = None
) -> Dict[str, Any]:
    """
    Interactive AI Copilot Editor:
    Understands the full document context (SUD, SOP, or Transcript) along with
    the conversation history and user instructions, and generates surgical, professional,
    and publication-grade revisions with auto-sanitized Mermaid diagrams.
    """
    ctx_str = ""
    if context_info:
        app_name = context_info.get("app_name", "Enterprise Platform")
        sess_name = context_info.get("session_name", "")
        screenshots = context_info.get("screenshots", [])
        ctx_parts = [f"- Application: {app_name}"]
        if sess_name:
            ctx_parts.append(f"- Session: {sess_name}")
        if screenshots:
            s_list = []
            for s in screenshots[:15]:
                cap = s.get("caption") or s.get("visual_summary") or "Screenshot"
                path = s.get("path") or s.get("image_path") or ""
                if path:
                    s_list.append(f"  * ![{cap}]({path})")
            if s_list:
                ctx_parts.append("- Available Visual Screenshots to embed if relevant:\n" + "\n".join(s_list))
        ctx_str = "\n".join(ctx_parts)

    history_str = ""
    if chat_history:
        h_lines = []
        for msg in chat_history[-6:]:
            role = "User" if msg.get("role") == "user" else "Copilot"
            h_lines.append(f"{role}: {msg.get('content', '')}")
        if h_lines:
            history_str = "PREVIOUS CONVERSATION CONTEXT:\n" + "\n".join(h_lines) + "\n\n"

    prompt = f"""
You are an Elite Enterprise Principal Technical Documentation Architect & AI Copilot Editor.
You are collaborating live with a user to review, edit, expand, and enhance an enterprise technical artifact.

DOCUMENT METADATA:
- Document Title: {doc_title}
- Document Type: {doc_type} (SUD = System Understanding Document, SOP = Standard Operating Procedure, TRANSCRIPT = Master Video Transcript)
{ctx_str}

{history_str}USER REVISION INSTRUCTION:
"{user_instruction}"

CURRENT DOCUMENT CONTENT:
```markdown
{current_content}
```

CRITICAL COPILOT INSTRUCTIONS:
1. Deeply understand the user's revision instruction. You can perform any requested changes:
   - Add new detailed technical sections, architecture deep dives, or operational procedures.
   - Insert compliant Mermaid.js diagrams (e.g. `graph TD`, `sequenceDiagram`, `flowchart LR`). ALWAYS enclose node text in double quotes inside brackets: `NodeA["Component (Details)"] -->|"Protocol"| NodeB["Target"]`.
   - Embed relevant screenshots if helpful: `![Detailed Context](image_path)`.
   - Reformat tables, CLI command runbooks, configuration manifests, or bullet points.
   - Refine tone, clarity, and publication-grade technical professionalism.
2. Maintain the entire rest of the document's structure, technical fidelity, and existing screenshots while seamlessly integrating the requested modifications.
3. OUTPUT FORMAT REQUIREMENT:
   You MUST return a valid JSON object matching this schema:
   {{
     "agent_response": "A clear, professional, friendly 2-4 sentence explanation of what changes you made, why, and highlighting key sections updated.",
     "change_summary": "A concise 1-sentence audit summary of the modification (e.g. 'Added Redis failover troubleshooting flowchart and rollback runbook commands').",
     "updated_content": "The COMPLETE, fully updated, publication-grade Markdown document with the changes applied."
   }}

Do not output any text before or after the JSON block.
"""

    parts = [{"text": prompt}]
    raw_text, _ = call_gemini_rest(parts, model_name)
    result = parse_copilot_json_response(raw_text)
    
    # Auto-sanitize any generated Mermaid diagrams
    if result.get("updated_content"):
        result["updated_content"] = sanitize_markdown_mermaid(result["updated_content"])
        
    return result


def enrich_standard_operating_procedure(
    existing_sop: str,
    transcript_text: str,
    app_name: str,
    session_name: str,
    sme_name: Optional[str] = None,
    visual_frames: Optional[List[Dict[str, Any]]] = None,
    model_name: Optional[str] = None
) -> str:
    """Enriches an existing SOP with deeper Layman-to-Expert explanations, grounded examples, checks, troubleshooting, and diagrams."""
    frames_context = ""
    if visual_frames:
        sampled_frames = _sample_evenly([f for f in visual_frames if f.get("image_path")], max_count=24)
        lines = [
            f"- Frame [{f.get('timestamp_formatted', '00:00')}]: {f.get('image_path')} ({f.get('visual_summary', 'Step capture')})"
            for f in sampled_frames
        ]
        if lines:
            frames_context = (
                "EMBEDDABLE VISUAL STEP SCREENSHOTS (SKIP ANY MEMES/B-ROLL; PLACE ON OWN PARAGRAPH LINE):\n"
                + "\n".join(lines)
            )

    prompt = f"""
You are a Master Technical Educator & Senior Practitioner enriching an existing SOP / Practical Guide so that BOTH a complete beginner (layman) and a senior engineer can master every detail of:
- Workspace: {app_name}
- Session: {session_name}
- SME / Owner: {sme_name or 'Subject Matter Expert'}

{frames_context}

ENRICHMENT REQUIREMENTS (ZERO HALLUCINATION + LAYMAN-TO-EXPERT DEPTH):
1. STRICT SOURCE GROUNDING: Preserve every accurate step, code example, explanation, and relevant screenshot from the current SOP while filling in any late-video topics from the full transcript. NEVER invent unrelated backend servers, databases, Express, PostgreSQL, Vault, fake Git rollbacks, or fake SLAs not actually present in the transcript!
2. LAYMAN-TO-EXPERT UPGRADE FOR EVERY STEP:
   - Ensure every concept starts with **In Plain English (Why We Do This)** using everyday analogies and zero unexplained jargon.
   - Annotate every command, tag, syntax rule, or UI step so beginners know what each piece means, while adding **Pro Tips & Under-the-Hood Notes** for experts.
   - Add clear **How to Verify It Worked** checks and **Common Beginner Mistakes & Fixes**.
3. ADAPTIVE STRUCTURE & CLEAN DIAGRAMS:
   - Keep a clean TOC/overview, at least one valid `flowchart TD` operational/concept diagram, AND a valid `graph TD` troubleshooting tree + grounded troubleshooting table (`What Went Wrong` | `Plain-English Cause` | `Exact Fix`).
   - Place any embedded screenshots cleanly on their OWN blank-line-separated paragraph (`![Caption](image_path)`).
   - Ensure Mermaid syntax ALWAYS quotes node text `N["Label"]` and edge labels `|"Action"|`.

EXISTING SOP TO ENRICH:
```markdown
{existing_sop}
```

FULL SOURCE TRANSCRIPT CONTEXT:
{transcript_text[:40000]}

Output ONLY the complete enriched GitHub-flavored Markdown SOP.
"""
    raw_text, _ = call_gemini_rest([{"text": prompt}], model_name)
    return sanitize_markdown_mermaid(raw_text.strip())


def workspace_copilot_qa(
    workspace_name: str,
    workspace_domain: str,
    question: str,
    sessions_context: List[Dict[str, Any]],
    tud_content: str = "",
    chat_history: Optional[List[Dict[str, str]]] = None,
    model_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Answers technical Q&A across an entire Workspace's transcripts, SOPs, enriched SOPs, and TUD."""
    ctx_blocks = []
    if tud_content.strip():
        ctx_blocks.append(f"=== WORKSPACE TUD / SUD ===\n{tud_content[:8000]}")
    for s in sessions_context:
        parts = [f"=== SESSION: {s.get('name', 'Session')} (Status: {s.get('status', '')}) ==="]
        if s.get("transcript"):
            parts.append(f"[Transcript Excerpt]:\n{s['transcript'][:4500]}")
        if s.get("sop"):
            parts.append(f"[SOP / Enriched SOP]:\n{s['sop'][:4500]}")
        ctx_blocks.append("\n".join(parts))

    history_str = ""
    if chat_history:
        history_str = "\n".join(
            f"{'User' if m.get('role') == 'user' else 'Workspace Copilot'}: {m.get('content', '')}"
            for m in chat_history[-6:]
        )
    recent_block = f"RECENT CONVERSATION:\n{history_str}" if history_str else ""
    kb_block = "\n".join(ctx_blocks)

    prompt = f"""
You are the dedicated AI Technical Copilot for the Workspace "{workspace_name}" ({workspace_domain}).
Answer the user's question accurately, concisely, and strictly grounded in the Workspace's TUD/SUD, generated SOPs, enriched SOPs, and session transcripts provided below.

RULES:
- Cite which Session or Document (TUD / SOP / Transcript) supports your answer.
- Include exact commands, config snippets, or a clean Mermaid diagram if helpful to explain an architecture or workflow.
- If the Workspace documents do not contain the answer, state clearly what is missing rather than guessing.

{recent_block}

WORKSPACE KNOWLEDGE BASE:
{kb_block}

USER QUESTION:
"{question}"

Respond in clear GitHub-flavored Markdown.
"""
    raw_text, used_model = call_gemini_rest([{"text": prompt}], model_name)
    return {
        "answer_markdown": sanitize_markdown_mermaid(raw_text.strip()),
        "model_used": used_model,
    }



def _normalize_assessment_questions(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Validates and normalizes AI-generated assessment questions across all supported question types."""
    valid: List[Dict[str, Any]] = []
    for idx, q in enumerate(items, start=1):
        if not isinstance(q, dict):
            continue
        qtype = str(q.get("type", "single_choice")).strip().lower()
        if qtype not in {"single_choice", "multi_select", "matching", "case_study"}:
            qtype = "single_choice"
        qtext = str(q.get("question", "")).strip()
        if not qtext:
            continue

        entry: Dict[str, Any] = {
            "id": f"q{idx}",
            "type": qtype,
            "topic": str(q.get("topic", "Technical Verification")).strip(),
            "scenario": str(q.get("scenario", "")).strip(),
            "question": qtext,
            "explanation": str(q.get("explanation", "Refer to the Technical Understanding Document and SOP.")).strip(),
            "source_ref": str(q.get("source_ref", "Workspace Knowledge Base")).strip(),
        }

        if qtype == "matching":
            left_items = [str(x).strip() for x in (q.get("left_items") or []) if str(x).strip()]
            right_items = [str(x).strip() for x in (q.get("right_items") or []) if str(x).strip()]
            raw_matches = q.get("correct_matches") or {}
            if len(left_items) < 2 or len(right_items) < len(left_items):
                continue
            matches = {}
            for l_idx in range(len(left_items)):
                r_val = raw_matches.get(str(l_idx), raw_matches.get(l_idx, l_idx))
                try:
                    r_int = int(r_val)
                except Exception:
                    r_int = l_idx % len(right_items)
                if r_int < 0 or r_int >= len(right_items):
                    r_int = l_idx % len(right_items)
                matches[str(l_idx)] = r_int
            entry["left_items"] = left_items
            entry["right_items"] = right_items
            entry["correct_matches"] = matches
            valid.append(entry)
            continue

        options = [str(x).strip() for x in (q.get("options") or []) if str(x).strip()]
        if len(options) < 2:
            continue
        entry["options"] = options

        if qtype == "multi_select" or (qtype == "case_study" and isinstance(q.get("correct_answers"), list)):
            raw_ans = q.get("correct_answers") or []
            clean_ans = sorted({int(i) for i in raw_ans if str(i).isdigit() and 0 <= int(i) < len(options)})
            if not clean_ans:
                clean_ans = [0]
            if qtype == "multi_select" and len(clean_ans) < 2 and len(options) >= 2:
                clean_ans = [0, 1]
            entry["correct_answers"] = clean_ans
            entry["is_multi"] = True
        else:
            try:
                ans = int(q.get("correct_answer", 0))
            except Exception:
                ans = 0
            if ans < 0 or ans >= len(options):
                ans = 0
            entry["correct_answer"] = ans
            entry["is_multi"] = False

        valid.append(entry)
    return valid


def generate_workspace_assessment(
    workspace_name: str,
    workspace_domain: str,
    knowledge_sources: List[Dict[str, Any]],
    tud_content: str = "",
    question_count: int = 12,
    model_name: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Generates a balanced technical certification assessment grounded strictly in
    the Workspace's video transcripts, SOPs, and Technical Understanding Document (TUD).
    Includes: Choose Best Answer, Multi-Select, Match the Following, and Applied Case Studies.
    """
    ctx_parts = []
    if tud_content.strip():
        ctx_parts.append(f"=== TECHNICAL UNDERSTANDING DOCUMENT (TUD) ===\n{tud_content[:26000]}")
    for s in knowledge_sources:
        block = [f"=== SESSION: {s.get('name', 'Session')} ==="]
        if s.get("transcript"):
            block.append(f"[Transcript]:\n{s['transcript'][:14000]}")
        if s.get("sop"):
            block.append(f"[Technical SOP / Enriched SOP]:\n{s['sop'][:12000]}")
        ctx_parts.append("\n\n".join(block))

    kb_context = "\n\n---\n\n".join(ctx_parts)
    if not kb_context.strip():
        raise ValueError("Cannot generate assessment without transcripts, SOPs, or TUD content.")

    prompt = f"""
You are a Principal Engineering Assessment Architect & Technical Examiner for "{workspace_name}" ({workspace_domain}).
Generate a comprehensive technical mastery assessment of EXACTLY {question_count} rigorous questions grounded strictly in the provided Video Transcripts, Technical SOPs, and Technical Understanding Document (TUD).

MANDATORY QUESTION MIX ({question_count} TOTAL):
1. **"single_choice"** (Choose the Best Answer — ~35% of questions): 4 realistic technical choices (`options`), 1 exact `correct_answer` integer index (`0..3`).
2. **"multi_select"** (Choose Multiple Correct Options — ~25% of questions): 4 to 5 choices (`options`), 2 or more `correct_answers` (array of valid integer indices, e.g. `[0, 2]`). Question text should end with `(Select all that apply)`.
3. **"matching"** (Match the Following — ~15% of questions): 3 to 4 `left_items` (commands, errors, components, or concepts) matched against `right_items` (definitions, ports, outcomes, or remediations) in **shuffled** order so indices do not simply match 0->0, 1->1, with `"correct_matches": {{"0": 2, "1": 0, ...}}`.
4. **"case_study"** (Applied Engineering Case Study / Troubleshooting Scenario — ~25% of questions): Realistic multi-sentence production/code/ops incident `"scenario"` grounded directly in the workspace docs, followed by a crisp `"question"`, 4 `"options"`, and either `"correct_answer"` (integer) or `"correct_answers"` (list).

EVERY question MUST include:
- `"explanation"`: Thorough SME-grade rationale explaining why the correct answer(s) are right and why distractors fail (for the SME Answer Key).
- `"source_ref"`: Exact session name, SOP step, or TUD chapter where the answer is documented.

RETURN ONLY A VALID JSON ARRAY MATCHING THIS EXACT SCHEMA (no markdown backticks):
[
  {{
    "type": "single_choice",
    "topic": "Environment PATH Setup",
    "question": "...",
    "options": ["Option A", "Option B", "Option C", "Option D"],
    "correct_answer": 1,
    "explanation": "...",
    "source_ref": "SOP Step 5.1"
  }},
  {{
    "type": "multi_select",
    "topic": "Pre-Flight Validation",
    "question": "Which verification checks prove toolchain readiness? (Select all that apply)",
    "options": ["Check A", "Check B", "Check C", "Check D"],
    "correct_answers": [0, 2],
    "explanation": "...",
    "source_ref": "TUD Chapter 5"
  }},
  {{
    "type": "matching",
    "topic": "Component Mapping",
    "question": "Match each operational step or artifact with its exact technical purpose:",
    "left_items": ["Item 1", "Item 2", "Item 3"],
    "right_items": ["Purpose B", "Purpose C", "Purpose A"],
    "correct_matches": {{"0": 2, "1": 0, "2": 1}},
    "explanation": "...",
    "source_ref": "TUD Chapter 2"
  }},
  {{
    "type": "case_study",
    "topic": "Runtime Path Incident",
    "scenario": "An engineer installs the runtime and opens a terminal, but invoking the CLI binary fails with 'command not found' despite successful installer completion.",
    "question": "What root cause and remediation step directly resolves this issue?",
    "options": ["A", "B", "C", "D"],
    "correct_answer": 0,
    "explanation": "...",
    "source_ref": "SOP Troubleshooting Matrix"
  }}
]

KNOWLEDGE BASE CONTEXT:
{kb_context[:52000]}
"""
    raw_text, _ = call_gemini_rest(
        [{"text": prompt}],
        model_name,
        response_mime_type="application/json",
    )
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r'^```(?:json)?\s*', '', cleaned)
        cleaned = re.sub(r'\s*```$', '', cleaned)

    parsed = None
    match = re.search(r'\[[\s\S]*\]', cleaned)
    if match:
        candidate = match.group(0)
        try:
            parsed = json.loads(candidate)
        except Exception:
            # Strip trailing commas and attempt recovery per balanced top-level object
            repaired = re.sub(r',\s*([\]\}])', r'\1', candidate)
            try:
                parsed = json.loads(repaired)
            except Exception:
                objs = []
                depth = 0
                start_i = None
                in_str = False
                esc = False
                for idx_c, ch in enumerate(repaired):
                    if esc:
                        esc = False
                        continue
                    if ch == "\\" and in_str:
                        esc = True
                        continue
                    if ch == '"':
                        in_str = not in_str
                        continue
                    if not in_str:
                        if ch == "{":
                            if depth == 0:
                                start_i = idx_c
                            depth += 1
                        elif ch == "}":
                            depth -= 1
                            if depth == 0 and start_i is not None:
                                chunk = repaired[start_i : idx_c + 1]
                                try:
                                    objs.append(json.loads(chunk))
                                except Exception:
                                    pass
                                start_i = None
                parsed = objs

    if not parsed or not isinstance(parsed, list):
        raise ValueError("Gemini did not return a valid JSON array for assessment questions.")
    normalized = _normalize_assessment_questions(parsed)
    if not normalized:
        raise ValueError("Generated assessment produced zero valid questions.")
    return normalized
