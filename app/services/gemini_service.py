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
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-flash-latest",
    "gemini-2.5-pro"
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

def call_gemini_rest(parts: List[Dict[str, Any]], requested_model: Optional[str] = None) -> tuple:
    """
    Calls Google Gemini generateContent REST endpoint with automatic model fallback.
    """
    key = get_api_key()
    target = requested_model or get_setting("gemini_model", "gemini-3.1-flash-lite")
    if not target or "1.5" in target or "2.0" in target:
        target = "gemini-3.1-flash-lite"
    models_to_try = [target] + [m for m in RECOMMENDED_MODELS if m != target]
    
    payload = {
        "contents": [
            {
                "parts": parts
            }
        ],
        "generationConfig": {
            "maxOutputTokens": 32768,
            "temperature": 0.2
        }
    }
    
    last_error = None
    for model_name in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={key}"
        print(f"[Gemini REST] Calling generateContent with model: {model_name}...")
        
        try:
            r = requests.post(url, json=payload, timeout=30)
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
                # Fallback for 404 (deprecated), 503 (high demand), 429 (rate limit)
                if r.status_code in [404, 503, 429]:
                    time.sleep(1)
                    continue
                else:
                    raise last_error
        except Exception as e:
            last_error = e
            time.sleep(1)
            continue
            
    if last_error:
        raise last_error
    raise RuntimeError("All candidate Gemini models failed.")

def test_gemini_connection(api_key: str, model_name: Optional[str] = None) -> Dict[str, Any]:
    try:
        target = model_name or get_setting("gemini_model", "gemini-3.5-flash-lite")
        if not target or "1.5" in target or "2.0" in target:
            target = "gemini-3.5-flash-lite"
        models_to_try = [target] + [m for m in RECOMMENDED_MODELS if m != target]
        
        for model in models_to_try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            payload = {"contents": [{"parts": [{"text": "Ping. Respond with 'Connection Successful'."}]}]}
            try:
                r = requests.post(url, json=payload, timeout=25)
                if r.status_code == 200:
                    data = r.json()
                    text = data['candidates'][0]['content']['parts'][0]['text'].strip()
                    return {
                        "success": True,
                        "message": f"Connected to Google Gemini API using {model}!",
                        "response": text,
                        "model_used": model
                    }
                elif r.status_code in [404, 503, 429]:
                    continue
                else:
                    return {"success": False, "error": r.text}
            except Exception:
                continue
                
        return {"success": False, "error": "All tested Gemini models were unavailable or returned rate limits. Please check your API key in Google AI Studio."}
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

def generate_multimodal_transcript(
    file_path: str,
    sme_name: Optional[str] = None,
    session_name: Optional[str] = None,
    model_name: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Uploads media to Gemini File API and generates a dense, timestamped multimodal transcript.
    """
    media_info = upload_media_to_gemini(file_path)
    
    prompt = f"""
You are an expert technical transcription system and documentation engineer.
Perform an in-depth, complete transcription of this technical video/audio recording for session '{session_name or 'Knowledge Transfer'}'.
The designated Subject Matter Expert (SME) is: {sme_name or 'Speaker'}.

INSTRUCTIONS FOR COMPLETE & DENSE TRANSCRIPTION:
1. Transcribe the ENTIRE recording continuously from start (00:00) to finish without skipping ahead or omitting sections.
2. Provide frequent, granular segments (typically every 20 to 60 seconds). Do NOT provide a high-level summary.
3. For each segment, output:
   - "timestamp_seconds": float (e.g. 42.0)
   - "timestamp_formatted": string (e.g. "00:42")
   - "speaker": speaker's name or role (e.g. "{sme_name or 'SME'}", "Engineer", "Participant")
   - "text": the actual verbatim spoken dialogue and detailed technical explanations, including code mentions, architecture choices, and tools discussed.
   - "visual_summary": a clear, specific description of what is displayed visually on screen at this moment (e.g. "Slide: Forward Deployed Engineer role comparison", "Architecture diagram: Cloudflare WAF routing to Kubernetes ingress", "Terminal: running docker compose up -d", "Browser console: Network tab showing 200 OK").

CRITICAL FORMAT REQUIREMENT:
Return ONLY a valid JSON array of objects. Do not include markdown code block backticks or extra text outside the JSON array.
[
  {{
    "timestamp_seconds": 0.0,
    "timestamp_formatted": "00:00",
    "speaker": "{sme_name or 'SME'}",
    "text": "Hello everyone and welcome back to the session...",
    "visual_summary": "Presenter speaking to camera with session title slide"
  }}
]
"""
    parts = [
        {
            "file_data": {
                "mime_type": media_info["mime_type"],
                "file_uri": media_info["uri"]
            }
        },
        {
            "text": prompt
        }
    ]
    
    raw_text, _ = call_gemini_rest(parts, model_name)
    return repair_and_parse_json_transcript(raw_text, sme_name or "SME")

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
        ts_sec = float(seg.get("timestamp_seconds", 0.0))

        # Check for visual screen transition
        matched_img = None
        if frames:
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

        # Natural speaker dialogue flow
        if spk != last_speaker:
            lines.append(f"\n**{spk}:**  \n{txt}\n")
            last_speaker = spk
        else:
            lines.append(f"{txt}\n")

    return "\n".join(lines)


def generate_application_system_understanding_document(
    app_name: str,
    app_description: Optional[str],
    selected_sessions: List[Dict[str, Any]],
    focus_topics: Optional[str] = None,
    sme_lead: Optional[str] = None,
    model_name: Optional[str] = None
) -> str:
    """
    Synthesizes an exhaustive, multi-session Master System Understanding Document (SUD)
    for the entire Application based on selected session transcripts, SOPs, and visual blueprints.
    """
    sessions_context = []
    all_screenshots = []

    for s in selected_sessions:
        s_title = s.get("name", "Session")
        s_sme = s.get("sme_name", "SME")
        s_trans = s.get("transcript_content", "")
        s_sop = s.get("sop_content", "")
        s_imgs = s.get("visual_screenshots", [])

        sec_text = [f"### Session: {s_title} (SME: {s_sme})"]
        if s_trans:
            sec_text.append(f"**Session Transcript / Technical Walkthrough:**\n{s_trans[:7000]}")
        if s_sop:
            sec_text.append(f"**Operational Procedures & Runbooks Covered:**\n{s_sop[:3500]}")
        sessions_context.append("\n\n".join(sec_text))

        for img in s_imgs:
            if img.get("image_path") and not any(x["image_path"] == img["image_path"] for x in all_screenshots):
                all_screenshots.append(img)

    context_str = "\n\n---\n\n".join(sessions_context)

    screenshots_str = ""
    if all_screenshots:
        s_lines = [
            f"- Screenshot [{x.get('timestamp_formatted', '00:00')}]: {x['image_path']} (Context: {x.get('visual_summary', 'Architecture slide')})"
            for x in all_screenshots[:25]
        ]
        screenshots_str = (
            "AVAILABLE RELEVANT VISUAL BLUEPRINTS & SCREENSHOTS FROM SESSIONS:\n"
            + "\n".join(s_lines)
            + "\n\nCRITICAL INSTRUCTION: Embed the most relevant architecture screenshots and diagrams into the SUD markdown using ![Contextual Caption](image_path).\n"
        )

    topics_instruction = ""
    if focus_topics and focus_topics.strip():
        topics_instruction = f"\nUSER-SELECTED FOCUS TOPICS & DOMAIN EMPHASIS:\nEnsure the SUD gives special, deep technical attention to: {focus_topics.strip()}\n"

    prompt = f"""
You are a Principal Enterprise Systems Architect and Distinguished Systems Engineer.
Synthesize an EXHAUSTIVE, PUBLICATION-GRADE Master System Understanding Document (SUD) for the entire application:
- Application Name: {app_name}
- Application Scope & Description: {app_description or 'Mission-Critical Enterprise Platform'}
- Primary SME / Technical Authority: {sme_lead or 'Principal Technical Architect'}
- Synthesized Sessions Count: {len(selected_sessions)}

{screenshots_str}
{topics_instruction}

SYNTHESIS OBJECTIVES & UNRESTRICTED ARCHITECTURAL ANALYSIS:
1. HOLISTIC APPLICATION-LEVEL ARCHITECTURE (NO RIGID OR COOKIE-CUTTER TEMPLATES):
   - You are synthesizing across {len(selected_sessions)} technical sessions into a single definitive Master SUD.
   - Do NOT force a generic boilerplate outline. Structure the document organically and comprehensively based on the actual components, technologies, frameworks, and architecture revealed across all selected sessions.
   - Formulate sections that cover:
     * Executive Overview, System Mission & Business Capabilities
     * End-to-End System Architecture Topology & Subsystems
     * Component Deep Dives (Microservices, Control/Data Planes, Storage, Caching, Event Brokers)
     * Data Models, Transaction Lifecycles, and Inbound/Outbound Protocols (gRPC/REST/Kafka/GraphQL)
     * Network Topology, Ingress/Egress, DNS, and VPC routing
     * Security, Identity & Access Management (OAuth2/OIDC, IAM/IRSA, Secrets, mTLS, RBAC)
     * Scalability, Resilience, High Availability & Auto-scaling policies
     * Operational Gotchas, Known Technical Debt, Tribal Knowledge & Constraints
     * Enterprise Knowledge Transfer Verification & Sign-off

2. MANDATORY MULTIPLE CUSTOM MERMAID.JS DIAGRAMS (AT LEAST 3 TO 5 DIAGRAMS):
   Every diagram must be rich, precise, and directly model the application's actual architecture:
   - Diagram 1: High-Level System Architecture & Component Topology (`graph TD` or `flowchart LR`).
   - Diagram 2: Cross-Service Request / Data Flow Sequence (`sequenceDiagram`).
   - Diagram 3: Infrastructure / Network Ingress & Egress Map (`graph TD`).
   - Diagram 4: State Machine or Event Pipeline Lifecycle (`stateDiagram-v2` or `flowchart TD`).

   *** STRICT MERMAID SYNTAX RULES ***:
   - ALWAYS enclose EVERY node text in double quotes inside brackets: `NodeA["Component Name (Details)"] -->|"Protocol / Action"| NodeB["Target Component"]`.
   - Never leave unquoted slashes (/), parentheses (), colons (:), or dashes (-) inside node names or edge labels.

3. EXTREME TECHNICAL DEPTH:
   - Detail concrete libraries, cloud services (AWS/GCP/Azure/Kubernetes), ports, protocols, data schemas, and configuration parameters.
   - Incorporate the tribal knowledge and unwritten nuances shared by the SMEs during the recorded sessions.

4. EMBED RELEVANT UNIQUE SCREENSHOTS:
   - Embed the best architecture slides and UI/console diagrams from the sessions directly into the markdown: `![Caption](image_path)`.

Format the document in rich, publication-grade GitHub-flavored Markdown.

---
RECORDINGS & SESSIONS CONTEXT:
{context_str}
"""
    parts = [{"text": prompt}]
    sud_content, _ = call_gemini_rest(parts, model_name)
    return sanitize_markdown_mermaid(sud_content.strip())


def generate_standard_operating_procedure(
    transcript_text: str,
    app_name: str,
    session_name: str,
    sme_name: Optional[str] = None,
    visual_frames: Optional[List[Dict[str, Any]]] = None,
    model_name: Optional[str] = None
) -> str:
    """
    Generates an actionable, highly detailed, video-tailored Standard Operating Procedure (SOP) / Runbook
    with procedural flowcharts, decision trees, exact commands, and step screenshots.
    """
    frames_context = ""
    if visual_frames:
        frame_items = []
        for f in visual_frames:
            img = f.get("image_path")
            ts = f.get("timestamp_formatted", "00:00")
            vis = f.get("visual_summary", "Operational step screen")
            if img:
                frame_items.append(f"- Step Screenshot [{ts}]: {img} (Context: {vis})")
        if frame_items:
            frames_context = "AVAILABLE STEP SCREENSHOTS TO EMBED:\n" + "\n".join(frame_items) + "\n\nCRITICAL INSTRUCTION FOR SOP IMAGES: In the procedural execution steps, wherever a console, terminal, or UI appeared in the video, embed the screenshot directly: ![Step Verification Screenshot](image_path).\n"

    prompt = f"""
You are a Principal Site Reliability Engineer (SRE), Lead DevOps Architect, and Systems Operations Specialist.
Conduct a DEEP OPERATIONAL ANALYSIS of the recording and generate a PRODUCTION-GRADE, HIGHLY ACTIONABLE Standard Operating Procedure (SOP) / Runbook for:
- System / Application: {app_name}
- Operation / Session: {session_name}
- SME / Lead Engineer: {sme_name or 'Lead SRE'}

{frames_context}

CRITICAL OPERATIONAL OBJECTIVES:
1. DISTINCT, VIDEO-TAILORED OPERATIONAL STRUCTURE (NO RIGID OR COOKIE-CUTTER TEMPLATES):
   - This SOP must have a COMPLETELY DIFFERENT structure from the SUD. It must NOT repeat architectural overviews; it is a HANDS-ON, EXECUTABLE RUNBOOK.
   - Do NOT force a rigid generic template. Structure the procedure dynamically based on the exact operational workflow demonstrated or instructed in the video.
   - Tailor the sections directly to what was shown:
     * If the video is an Initial Setup / Provisioning Guide: structure with Pre-flight Environment Prerequisites, IAM & Credential configuration, CLI Toolchain setup, Cluster / Resource Creation, Manifest Deployment, Verification Assertions, and Day-2 Operations.
     * If the video is an Operational Maintenance / Update / Migration: structure with Pre-maintenance Health Validation, Maintenance Window Triggers, Execution Steps, Traffic Shifting, Canary Validation, and Zero-Downtime Rollback.
     * If the video is Troubleshooting / Incident Response: structure with Incident Triaging, Log & Metric Telemetry Inspection, Fault Isolation, Remediation Actions, and Post-Mortem Verification.

2. MANDATORY OPERATIONAL MERMAID.JS FLOWCHARTS & DECISION TREES (INCLUDE AT LEAST 1 TO 2 DIAGRAMS):
   You MUST include:
   - Diagram 1: Visual Procedural Flowchart showing sequential execution gates, milestone approvals, and automated checks (`flowchart TD`).
   - Diagram 2: Troubleshooting Decision Tree / Remediation Flowchart mapping potential failure symptoms to recovery actions (`graph TD`).

   *** CRITICAL MERMAID SYNTAX RULES ***:
   - ALWAYS enclose EVERY node text in double quotes inside brackets: `Step1["Run kubectl get pods -A"] --> Check1{"All Pods Running?"}`.
   - Decision branches: `Check1 -->|"Yes"| Step2["Proceed to Ingress Setup"]` and `Check1 -->|"No"| Fix1["Inspect Describe Pods & Logs"]`.
   - NEVER leave unquoted slashes (/), parentheses (), colons (:), or dashes (-) inside node names or edge labels.

3. READY-TO-COPY TERMINAL COMMANDS & CONFIGURATION SNIPPETS:
   - Provide exact, ready-to-run terminal commands (e.g., `aws`, `kubectl`, `helm`, `docker`, `curl`, `git`, `python`, `npm`), including real flags and arguments discussed in the video.
   - Provide exact configuration file snippets (YAML, JSON, .env, HCL/Terraform) with parameter commentary.
   - For every major step, include:
     * **Exact Command / Action**
     * **Expected Output Signature** (stdout / UI state)
     * **Health Check & Verification Assertion**
     * **Immediate Rollback Trigger** if step fails

4. COMPREHENSIVE TROUBLESHOOTING & EMERGENCY ROLLBACK:
   - Provide a granular troubleshooting matrix mapping symptoms and error codes seen in the video to root causes and fixes.
   - Provide an explicit reverse rollback procedure with commands to return the system safely to its previous stable state.

5. EMBED STEP SCREENSHOTS:
   - Embed the relevant screenshots directly at the operational step where the console, terminal, or UI appeared: `![Step Verification Screenshot](image_path)`.

Format the SOP in actionable, high-clarity GitHub-flavored Markdown.

---
Session Spoken Dialogue & Context:
{transcript_text}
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
