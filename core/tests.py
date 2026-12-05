import datetime
import os
import shutil
import tempfile
from unittest.mock import patch

import cv2
import numpy as np
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.utils import timezone

from core.models import (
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
)
from core.services.course_builder import get_course_pending_updates
from core.services.media_compression import (
    MAX_UPLOAD_BYTES,
    compress_and_store_video_with_auto_split,
    extract_and_compress_frames_to_db,
    validate_media_size_under_limit,
)

User = get_user_model()


class LTSSDjangoPlatformTests(TestCase):
    def test_first_run_superuser_setup_and_admin_access(self):
        client = Client()
        # No superuser exists yet -> /setup-superuser/ works
        resp = client.get("/setup-superuser/")
        self.assertEqual(resp.status_code, 200)

        post_resp = client.post(
            "/setup-superuser/",
            {
                "username": "platform_super",
                "full_name": "Platform Architect",
                "email": "super@example.com",
                "password": "StrongPass!2026",
                "confirm_password": "StrongPass!2026",
            },
        )
        self.assertEqual(post_resp.status_code, 302)
        self.assertTrue(
            User.objects.filter(username="platform_super", is_superuser=True).exists()
        )

        # Once superuser exists, /setup-superuser/ locks out permanently
        locked = client.get("/setup-superuser/")
        self.assertEqual(locked.status_code, 302)

        # Superuser can open /admin/ Django Admin and /settings/
        admin_resp = client.get("/admin/")
        self.assertEqual(admin_resp.status_code, 200)
        self.assertContains(admin_resp, "LTSS.ai Superuser Administration")

        settings_resp = client.get("/settings/")
        self.assertEqual(settings_resp.status_code, 200)

    def test_rbac_roles_and_workspace_tud_sop_flows(self):
        lead = User.objects.create_user("lead_user", "lead@example.com", "LeadPass!2026")
        UserProfile.objects.filter(user=lead).update(role="lead")

        viewer = User.objects.create_user(
            "readonly_user", "ro@example.com", "ViewerPass!2026"
        )
        UserProfile.objects.filter(user=viewer).update(role="readonly")

        # Read-only cannot mutate or access admin/settings
        ro_client = Client()
        self.assertTrue(
            ro_client.login(username="readonly_user", password="ViewerPass!2026")
        )
        self.assertEqual(ro_client.get("/").status_code, 200)
        self.assertEqual(
            ro_client.post("/workspaces/create/", {"name": "Blocked"}).status_code, 403
        )
        self.assertEqual(ro_client.get("/settings/").status_code, 403)
        self.assertEqual(ro_client.get("/admin/").status_code, 302)

        # Lead creates workspace & sample session
        lead_client = Client()
        self.assertTrue(lead_client.login(username="lead_user", password="LeadPass!2026"))
        r_ws = lead_client.post(
            "/workspaces/create/",
            {"name": "Cloud Billing Core", "domain": "FinTech"},
        )
        self.assertEqual(r_ws.status_code, 302)
        ws = Workspace.objects.get(name="Cloud Billing Core")

        # Removed demo seeding endpoints must return 404
        self.assertEqual(lead_client.post(f"/workspaces/{ws.id}/sessions/demo/").status_code, 404)

        # Create real session + transcript segments directly (zero sample seeding)
        sess = Session.objects.create(
            workspace=ws,
            name="Settlement Queue Architecture",
            duration="12:30",
            sme_name="Lead Architect",
            status="transcribed",
        )
        TranscriptSegment.objects.create(
            session=sess,
            timestamp_seconds=12.0,
            timestamp_formatted="00:12",
            speaker="Lead Architect",
            text="Requests arrive at the gateway and are dispatched through the Settlement Queue Kafka topic with idempotency keys.",
            order_idx=0,
        )
        Document.objects.create(
            workspace=ws,
            session=sess,
            doc_type="TRANSCRIPT",
            title="Master Transcript: Settlement Queue Architecture",
            content="# Master Video Transcript\n\n### [00:12] Lead Architect\nRequests arrive at the gateway and use the Settlement Queue Kafka topic.",
            version=1,
        )
        self.assertEqual(lead_client.post(f"/sessions/{sess.id}/generate-demo/").status_code, 404)

        # Generate Technical SOP from transcript (mocking Gemini REST)
        with patch(
            "core.views.generate_standard_operating_procedure",
            return_value="# Technical SOP\n\n```mermaid\ngraph TD\n  subgraph Verification Flow\n    A[\"Run healthz\"] --> B[\"Ready\"]\n  end\n```",
        ):
            r_sop = lead_client.post(f"/sessions/{sess.id}/generate-sop/")
            self.assertEqual(r_sop.status_code, 302)
        sop_doc = Document.objects.get(session=sess, doc_type="SOP")

        # Edit document and confirm Revision + Mermaid sanitization
        rev_count_before = Revision.objects.filter(document=sop_doc).count()
        r_upd = lead_client.post(
            f"/documents/{sop_doc.id}/update/",
            {
                "content": "# Updated SOP\n\n```mermaid\ngraph TD\n  subgraph Main Pipeline\n    A[Start] --> B[End]\n  end\n```",
                "change_notes": "Added pipeline flowchart",
            },
        )
        self.assertEqual(r_upd.status_code, 302)
        sop_doc.refresh_from_db()
        self.assertEqual(
            Revision.objects.filter(document=sop_doc).count(), rev_count_before + 1
        )
        self.assertIn('subgraph SG_1["Main Pipeline"]', sop_doc.content)

        # Verify real /workspaces/<id>/topics/ -> extract_relevant_topics_from_sessions wiring (no mocked key mismatch)
        with patch(
            "app.services.gemini_service.call_gemini_rest",
            return_value=(
                '[{"topic": "Settlement Queue", "description": "Kafka consumer retry loop", "relevant": true, "sessions": ["Queue Session"]}]',
                "gemini-test",
            ),
        ):
            r_topics_real = lead_client.post(
                f"/workspaces/{ws.id}/topics/",
                data='{"session_ids": [' + str(sess.id) + "]}",
                content_type="application/json",
            )
            self.assertEqual(r_topics_real.status_code, 200)
            self.assertEqual(r_topics_real.json()["topics"][0]["topic"], "Settlement Queue")

        # Topic extraction + filtered TUD generation + Copilot
        with patch(
            "core.views.extract_relevant_topics_from_sessions",
            return_value=[
                {"topic": "Settlement Queue", "description": "Kafka consumer", "relevant": True}
            ],
        ):
            r_topics = lead_client.post(
                f"/workspaces/{ws.id}/topics/",
                data='{"session_ids": [' + str(sess.id) + "]}",
                content_type="application/json",
            )
            self.assertEqual(r_topics.status_code, 200)
            self.assertTrue(r_topics.json()["success"])

        with patch(
            "core.views.generate_application_system_understanding_document",
            return_value="# Technical Understanding Document (TUD): Cloud Billing Core\n\nScope: Settlement Queue",
        ):
            r_tud = lead_client.post(
                f"/workspaces/{ws.id}/generate-tud/",
                {"session_ids": [str(sess.id)], "selected_topics": ["Settlement Queue"]},
            )
            self.assertEqual(r_tud.status_code, 302)
        tud_doc = Document.objects.get(workspace=ws, doc_type="TUD")

        with patch(
            "core.views.copilot_agent_edit",
            return_value={
                "agent_response": "Added SLO table",
                "change_summary": "Added SLO metrics",
                "updated_content": "# Technical SOP\nAdded SLO table.",
            },
        ):
            r_cop = lead_client.post(
                f"/documents/{tud_doc.id}/copilot/",
                data='{"instruction": "Add SLO table"}',
                content_type="application/json",
            )
            self.assertEqual(r_cop.status_code, 200)
            self.assertTrue(r_cop.json()["success"])

        # Enrich SOP action increments version + stores Revision
        with patch(
            "core.views.enrich_standard_operating_procedure",
            return_value="# Enriched Technical SOP\n\n```mermaid\nflowchart TD\n  A[\"Init\"] --> B[\"Verify\"]\n```",
        ):
            r_enrich = lead_client.post(f"/sessions/{sess.id}/enrich-sop/")
            self.assertEqual(r_enrich.status_code, 302)
        sop_doc.refresh_from_db()
        self.assertIn("Enriched Technical SOP", sop_doc.content)

        # Verify mandatory Technical-Purpose Acknowledgement gate present on authenticated view
        r_dash_ack = lead_client.get("/")
        self.assertEqual(r_dash_ack.status_code, 200)
        self.assertContains(r_dash_ack, "techPurposeAckModal")
        self.assertContains(r_dash_ack, "I Acknowledge")

        # Workspace-level AI Copilot Q&A persistence (New Chat + Reopen Old Chat + Delete)
        with patch(
            "core.views.workspace_copilot_qa",
            return_value={
                "answer_markdown": "```bash\necho verified\n```\n\n```mermaid\nflowchart TD\n  A[\"Start\"] --> B[\"Done\"]\n```\nVerified from **Cloud Billing Core** TUD & SOP.",
                "model_used": "gemini-3.5-flash",
            },
        ):
            r_ws_qa = lead_client.post(
                f"/workspaces/{ws.id}/copilot/",
                data='{"question": "What does the billing SOP verify?"}',
                content_type="application/json",
            )
            self.assertEqual(r_ws_qa.status_code, 200)
            qa_json = r_ws_qa.json()
            self.assertTrue(qa_json["success"])
            tid = qa_json["thread"]["id"]

            r_ws_qa2 = lead_client.post(
                f"/workspaces/{ws.id}/copilot/",
                data=f'{{"question": "Show verification command", "thread_id": {tid}}}',
                content_type="application/json",
            )
            self.assertEqual(r_ws_qa2.status_code, 200)
            self.assertEqual(r_ws_qa2.json()["thread"]["id"], tid)

            r_list = lead_client.get(f"/workspaces/{ws.id}/copilot/threads/")
            self.assertEqual(r_list.status_code, 200)
            self.assertEqual(len(r_list.json()["threads"]), 1)

            r_detail = lead_client.get(f"/workspaces/{ws.id}/copilot/threads/{tid}/")
            self.assertEqual(r_detail.status_code, 200)
            self.assertEqual(len(r_detail.json()["messages"]), 4)

            r_del = lead_client.post(f"/workspaces/{ws.id}/copilot/threads/{tid}/delete/")
            self.assertEqual(r_del.status_code, 200)
            self.assertEqual(len(lead_client.get(f"/workspaces/{ws.id}/copilot/threads/").json()["threads"]), 0)

        # Verify Permanent Chart Image Embedding in DOCX & PDF Exports
        import io
        import zipfile

        docx_chart_resp = lead_client.get(f"/documents/{sop_doc.id}/export/docx/")
        self.assertEqual(docx_chart_resp.status_code, 200)
        docx_bytes = b"".join(docx_chart_resp.streaming_content)
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            media_entries = [n for n in zf.namelist() if n.startswith("word/media/")]
            self.assertGreaterEqual(len(media_entries), 1, "Expected rendered Mermaid PNG inside exported DOCX")

        pdf_chart_resp = lead_client.get(f"/documents/{sop_doc.id}/export/pdf/")
        self.assertEqual(pdf_chart_resp.status_code, 200)
        pdf_bytes = b"".join(pdf_chart_resp.streaming_content)
        self.assertIn(b"/Subtype /Image", pdf_bytes)

        # Settings Gemini live models & speed benchmark endpoints
        super_u = User.objects.create_superuser("test_admin", "a@example.com", "AdminPass!2026")
        admin_c = Client()
        admin_c.force_login(super_u)
        with patch(
            "core.views.list_available_gemini_models",
            return_value=[{"name": "gemini-3.5-flash", "display_name": "Gemini 3.5 Flash"}],
        ):
            r_list = admin_c.post("/settings/gemini-models/", data='{"api_key": "k"}', content_type="application/json")
            self.assertEqual(r_list.status_code, 200)
            self.assertEqual(r_list.json()["models"][0]["name"], "gemini-3.5-flash")

        with patch(
            "core.views.test_gemini_connection",
            return_value={
                "success": True,
                "message": "Reachable! Fastest model: gemini-3.5-flash (310 ms)",
                "fastest_model": "gemini-3.5-flash",
                "models": [{"name": "gemini-3.5-flash", "reachable": True, "latency_ms": 310}],
                "benchmarks": [{"name": "gemini-3.5-flash", "reachable": True, "latency_ms": 310, "status": "ok"}],
            },
        ):
            r_bench = admin_c.post("/settings/test-gemini/", data='{"api_key": "k"}', content_type="application/json")
            self.assertEqual(r_bench.status_code, 200)
            self.assertEqual(r_bench.json()["fastest_model"], "gemini-3.5-flash")

        # Refine Transcript endpoint creates a refined Revision
        with patch(
            "core.views.refine_transcript_document",
            return_value="# Master Video Transcript\n\n## Chapter 1: Polished Technical Flow\nClean refined prose.",
        ):
            r_ref = lead_client.post(f"/sessions/{sess.id}/refine-transcript/")
            self.assertEqual(r_ref.status_code, 302)
        t_doc = Document.objects.get(session=sess, doc_type="TRANSCRIPT")
        self.assertIn("Polished Technical Flow", t_doc.content)

        # Workspace Technical Assessment (Single Best, Multi-Select, Matching, Case Study) + 90% Pass + SME Answer Key RBAC
        sample_questions = [
            {
                "id": "q1",
                "type": "single_choice",
                "topic": "Setup",
                "scenario": "",
                "question": "Which flag adds Python to PATH on Windows?",
                "options": ["Add python.exe to PATH", "Skip PATH", "Disable PIP", "Safe Mode"],
                "correct_answer": 0,
                "is_multi": False,
                "explanation": "SME_SECRET_RATIONALE_Q1",
                "source_ref": "SOP Step 1",
            },
            {
                "id": "q2",
                "type": "multi_select",
                "topic": "Validation",
                "scenario": "",
                "question": "Select two valid verification steps:",
                "options": ["python --version", "Ignore errors", "Run main.py", "Uninstall"],
                "correct_answers": [0, 2],
                "is_multi": True,
                "explanation": "SME_SECRET_RATIONALE_Q2",
                "source_ref": "SOP Step 6",
            },
            {
                "id": "q3",
                "type": "matching",
                "topic": "Types",
                "scenario": "",
                "question": "Match each construct to its purpose:",
                "left_items": ["str", "bool"],
                "right_items": ["True/False logic", "Text literal"],
                "correct_matches": {"0": 1, "1": 0},
                "explanation": "SME_SECRET_RATIONALE_Q3",
                "source_ref": "TUD Chapter 4",
            },
            {
                "id": "q4",
                "type": "case_study",
                "topic": "Troubleshooting",
                "scenario": "Terminal says python is not recognized after installation.",
                "question": "What resolves this incident?",
                "options": ["Modify installation and enable Add to PATH", "Delete source file", "Format drive", "Disable firewall"],
                "correct_answer": 0,
                "is_multi": False,
                "explanation": "SME_SECRET_RATIONALE_Q4",
                "source_ref": "SOP Troubleshooting",
            },
        ]
        with patch("core.views.generate_workspace_assessment", return_value=sample_questions):
            r_gen_a = lead_client.post(
                f"/workspaces/{ws.id}/assessments/generate/",
                {"title": "Python Mastery Exam", "question_count": "4", "pass_percentage": "90", "session_ids": [str(sess.id)]},
            )
            self.assertEqual(r_gen_a.status_code, 302)

        assess = Assessment.objects.get(title="Python Mastery Exam")
        self.assertEqual(assess.pass_percentage, 90)

        # Learner (readonly_user) sees quiz WITHOUT SME answer key/explanations
        learner_quiz = ro_client.get(f"/assessments/{assess.id}/")
        self.assertEqual(learner_quiz.status_code, 200)
        self.assertNotContains(learner_quiz, "SME_SECRET_RATIONALE")
        self.assertEqual(ro_client.get(f"/assessments/{assess.id}/answer-key/").status_code, 403)
        self.assertEqual(ro_client.get(f"/assessments/{assess.id}/answer-key/export/pdf/").status_code, 403)

        # Submit 3/4 correct (75%) -> FAILS 90% threshold
        ro_fail = ro_client.post(
            f"/assessments/{assess.id}/",
            {"q_q1": "0", "q_q2": ["0", "2"], "q_q3_m_0": "1", "q_q3_m_1": "0", "q_q4": "1"},
        )
        self.assertEqual(ro_fail.status_code, 200)
        att_fail = AssessmentAttempt.objects.filter(assessment=assess, user=viewer).first()
        self.assertFalse(att_fail.passed)
        self.assertEqual(att_fail.score_percent, 75.0)

        # Submit 4/4 correct (100%) -> PASSES >= 90% threshold
        ro_pass = ro_client.post(
            f"/assessments/{assess.id}/",
            {"q_q1": "0", "q_q2": ["0", "2"], "q_q3_m_0": "1", "q_q3_m_1": "0", "q_q4": "0"},
        )
        self.assertEqual(ro_pass.status_code, 200)
        att_pass = AssessmentAttempt.objects.filter(assessment=assess, user=viewer).first()
        self.assertTrue(att_pass.passed)
        self.assertEqual(att_pass.score_percent, 100.0)

        # SME user sees full Answer Key + Rationale + Attempts + Export
        sme_u = User.objects.create_user("sme_reviewer", "sme@example.com", "SmePass!2026")
        UserProfile.objects.filter(user=sme_u).update(role="sme")
        sme_c = Client()
        self.assertTrue(sme_c.login(username="sme_reviewer", password="SmePass!2026"))
        ak_resp = sme_c.get(f"/assessments/{assess.id}/answer-key/")
        self.assertEqual(ak_resp.status_code, 200)
        self.assertContains(ak_resp, "SME_SECRET_RATIONALE_Q1")
        self.assertEqual(sme_c.get(f"/assessments/{assess.id}/answer-key/export/docx/").status_code, 200)
        self.assertEqual(sme_c.get(f"/assessments/{assess.id}/answer-key/export/pdf/").status_code, 200)

    def test_video_db_compression_streaming_and_frame_extraction(self):
        lead = User.objects.create_user("media_lead", "m@example.com", "MediaPass!2026")
        UserProfile.objects.filter(user=lead).update(role="lead")
        ws = Workspace.objects.create(name="Streaming Ops", domain="Video", created_by=lead)
        sess = Session.objects.create(workspace=ws, name="Upload Compression Test")

        tmp_dir = tempfile.mkdtemp(prefix="ltss_test_vid_")
        mp4_path = os.path.join(tmp_dir, "synthetic_test.mp4")
        try:
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            out = cv2.VideoWriter(mp4_path, fourcc, 10.0, (320, 240))
            for i in range(25):
                frame = np.zeros((240, 320, 3), dtype=np.uint8)
                cv2.rectangle(
                    frame, (10 + i * 5, 20), (120 + i * 5, 160), (80, 180, 250), -1
                )
                out.write(frame)
            out.release()

            with open(mp4_path, "rb") as f:
                vid_bytes = f.read()

            client = Client()
            self.assertTrue(client.login(username="media_lead", password="MediaPass!2026"))
            uploaded = SimpleUploadedFile(
                "synthetic_test.mp4", vid_bytes, content_type="video/mp4"
            )
            resp = client.post(
                f"/sessions/{sess.id}/upload-media/",
                {"source_type": "manual_upload", "media_file": uploaded},
            )
            self.assertEqual(resp.status_code, 302)

            sess.refresh_from_db()
            media = sess.primary_media
            self.assertIsNotNone(media)
            self.assertGreater(media.original_size_bytes, 0)
            self.assertGreater(media.compressed_size_bytes, 0)
            self.assertLessEqual(media.compressed_size_bytes, media.original_size_bytes)

            # Verify HTTP Range 206 streaming directly from DB compressed blob
            stream_resp = client.get(
                f"/media/db/{media.id}/", HTTP_RANGE="bytes=0-127"
            )
            self.assertEqual(stream_resp.status_code, 206)
            self.assertEqual(len(stream_resp.content), 128)
            self.assertTrue(stream_resp["Content-Range"].startswith("bytes 0-127/"))

            # Verify WebP+Zlib DB keyframes + Word/PDF exports embedding DB images cleanly
            frames = extract_and_compress_frames_to_db(
                sess, mp4_path, candidate_step_seconds=1.0
            )
            self.assertGreaterEqual(len(frames), 1)
            frame_media = CompressedMedia.objects.filter(
                session=sess, asset_kind="frame"
            ).first()
            self.assertIsNotNone(frame_media)
            self.assertEqual(frame_media.compression_method, "webp_zlib")
            self.assertEqual(client.get(f"/media/db/{frame_media.id}/").status_code, 200)

            doc = Document.objects.create(
                workspace=ws,
                session=sess,
                doc_type="SOP",
                title="SOP with DB Frame",
                content=f"# SOP\n\n![Frame 1](/media/db/{frame_media.id}/)\n\nStep 1 complete.",
            )
            self.assertEqual(client.get(f"/documents/{doc.id}/export/docx/").status_code, 200)
            self.assertEqual(client.get(f"/documents/{doc.id}/export/pdf/").status_code, 200)

            # Verify session detail renders HTTP 200 cleanly when transcript_doc & sop_doc are BOTH None
            empty_sess = Session.objects.create(workspace=ws, name="Fresh Upload Session", status="uploading")
            empty_resp = client.get(f"/sessions/{empty_sess.id}/")
            self.assertEqual(empty_resp.status_code, 200)

            # Verify deleting a session mid-flight does not raise IntegrityError in compression/ingestion
            deleted_id = empty_sess.id
            empty_sess.delete()
            from core.views import _background_ingest_worker
            _background_ingest_worker(deleted_id, "url", "https://example.com/missing.mp4")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_no_demo_seeding_eta_and_learner_course_certification(self):
        lead = User.objects.create_user("course_lead", "clead@example.com", "LeadCourse!2026")
        UserProfile.objects.filter(user=lead).update(role="lead")

        learner = User.objects.create_user(
            "academy_learner", "learner@example.com", "LearnPass!2026", first_name="Aarav Mehta"
        )
        UserProfile.objects.filter(user=learner).update(role="learner")

        ws = Workspace.objects.create(
            name="Distributed Cache Platform",
            domain="Cloud Infrastructure",
            description="Redis Sentinel, eviction policies, and failover SOPs.",
            created_by=lead,
        )
        sess = Session.objects.create(
            workspace=ws,
            name="Redis Failover Deep Dive",
            duration="15:00",
            sme_name="Priya Nair",
            source_type="manual_upload",
            status="transcribed",
        )
        CompressedMedia.objects.create(
            session=sess,
            asset_kind="video",
            filename="redis_failover.mp4",
            mime_type="video/mp4",
            compression_method="ffmpeg_h264",
            original_size_bytes=2048,
            compressed_size_bytes=1024,
            data_blob=b"fake-mp4-stream",
        )
        Document.objects.create(
            workspace=ws,
            session=sess,
            doc_type="TRANSCRIPT",
            title="Master Transcript: Redis Failover",
            content="# Master Transcript\n\n### [00:10] Priya Nair\nExplaining Sentinel quorum and min-replicas-to-write.",
        )
        Document.objects.create(
            workspace=ws,
            session=sess,
            doc_type="SOP",
            title="Technical SOP: Redis Failover",
            content="# Technical SOP\n\n```bash\nredis-cli sentinel masters\n```",
        )
        Document.objects.create(
            workspace=ws,
            doc_type="TUD",
            title="Technical Understanding Book: Distributed Cache Platform",
            content="# Distributed Cache Platform TUD\n\nComplete architecture guide.",
        )
        assess = Assessment.objects.create(
            workspace=ws,
            title="Distributed Cache Certification Exam",
            description="Final technical exam",
            pass_percentage=90,
            questions_json=[
                {
                    "id": 1,
                    "type": "single_choice",
                    "topic": "Sentinel Quorum",
                    "question": "Which command inspects Redis Sentinel primary state?",
                    "options": ["sentinel masters", "ping pong", "drop db", "flushall"],
                    "correct_answer": 0,
                    "explanation": "sentinel masters inspects monitored primaries.",
                }
            ],
            created_by=lead,
        )

        # 1. Verify UI pages contain zero sample/demo buttons and expose ETA metadata
        lead_client = Client()
        self.assertTrue(lead_client.login(username="course_lead", password="LeadCourse!2026"))
        ws_page = lead_client.get(f"/workspaces/{ws.id}/")
        self.assertEqual(ws_page.status_code, 200)
        self.assertNotContains(ws_page, "Create Sample Architecture Session")
        self.assertContains(ws_page, "data-ltss-eta=")

        sess_page = lead_client.get(f"/sessions/{sess.id}/")
        self.assertEqual(sess_page.status_code, 200)
        self.assertNotContains(sess_page, "Populate Sample Architecture Data")
        self.assertContains(sess_page, "progEta")
        self.assertContains(sess_page, "data-ltss-eta=")

        prog_json = lead_client.get(f"/sessions/{sess.id}/progress/").json()
        self.assertIn("estimated_total_seconds", prog_json)
        self.assertIn("estimated_remaining_seconds", prog_json)

        # 2. Verify Learner role isolation & redirect from workspace authoring to /courses/
        l_client = Client()
        self.assertTrue(l_client.login(username="academy_learner", password="LearnPass!2026"))
        self.assertEqual(l_client.get("/").status_code, 302)
        self.assertTrue(l_client.get("/").url.endswith("/courses/"))
        self.assertEqual(l_client.get(f"/workspaces/{ws.id}/").status_code, 302)
        self.assertEqual(l_client.get(f"/assessments/{assess.id}/answer-key/").status_code, 403)
        self.assertEqual(l_client.get("/settings/").status_code, 403)

        # 3. Learner searches courses catalog & sees auto-created course from workspace artifacts
        cat_resp = l_client.get("/courses/?q=Distributed+Cache")
        self.assertEqual(cat_resp.status_code, 200)
        self.assertContains(cat_resp, "Distributed Cache Platform")
        self.assertEqual(l_client.get("/courses/?q=NonexistentStackXYZ").status_code, 200)
        self.assertNotContains(
            l_client.get("/courses/?q=NonexistentStackXYZ"), "Distributed Cache Platform"
        )

        course = Course.objects.get(workspace=ws)

        # 4. Step-by-step Course Player walks through Unified Lesson -> TUD -> Assessment
        p_resp = l_client.get(f"/courses/{course.id}/")
        self.assertEqual(p_resp.status_code, 200)
        self.assertContains(p_resp, "Video Lessons")
        self.assertContains(p_resp, "Master Transcript")
        self.assertContains(p_resp, "Technical SOP")
        self.assertContains(p_resp, "Architecture Book (TUD)")
        self.assertContains(p_resp, "Certification Exam")

        # Complete step 1 (lesson via alias or canonical step_key)
        step_resp = l_client.post(
            f"/courses/{course.id}/step/complete/",
            {
                "step_key": f"sess_{sess.id}_video",
                "next_step": f"sess_{sess.id}_lesson",
            },
        )
        self.assertEqual(step_resp.status_code, 302)
        prog = CourseProgress.objects.get(course=course, user=learner)
        self.assertIn(f"sess_{sess.id}_lesson", prog.completed_steps)

        # 5. Certificate stays locked when assessment fails (< 90%)
        fail_resp = l_client.post(f"/assessments/{assess.id}/", {"q_1": "2"})
        self.assertEqual(fail_resp.status_code, 200)
        self.assertFalse(CourseCertificate.objects.filter(course=course, user=learner).exists())
        self.assertEqual(l_client.get(f"/courses/{course.id}/certificate/pdf/").status_code, 403)

        # 6. Passing assessment at >= 90% unlocks Certificate & downloads valid PDF
        pass_resp = l_client.post(f"/assessments/{assess.id}/", {"q_1": "0"})
        self.assertEqual(pass_resp.status_code, 200)
        cert = CourseCertificate.objects.get(course=course, user=learner)
        self.assertEqual(cert.score_percent, 100.0)
        self.assertTrue(cert.certificate_code.startswith("LTSS-"))

        cert_page = l_client.get(f"/courses/{course.id}/certificate/")
        self.assertEqual(cert_page.status_code, 200)
        self.assertContains(cert_page, cert.certificate_code)
        self.assertContains(cert_page, "Aarav Mehta")

        pdf_resp = l_client.get(f"/courses/{course.id}/certificate/pdf/")
        self.assertEqual(pdf_resp.status_code, 200)
        pdf_bytes = b"".join(pdf_resp.streaming_content)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_video_limit_auto_split_snapshot_freeze_rich_course_and_mandatory_tracking(self):
        # 1. Verify strict < 750 MB validation
        validate_media_size_under_limit(749 * 1024 * 1024, "ok.mp4")
        with self.assertRaises(ValueError):
            validate_media_size_under_limit(MAX_UPLOAD_BYTES, "too_large.mp4")

        mgr = User.objects.create_user("mgr_user", "mgr@example.com", "MgrPass!2026", first_name="Riya Manager")
        UserProfile.objects.filter(user=mgr).update(role="manager")
        learner = User.objects.create_user("emp_learner", "emp@example.com", "EmpPass!2026", first_name="Kabir Dev")
        UserProfile.objects.filter(user=learner).update(role="learner")

        ws = Workspace.objects.create(
            name="Service Mesh Zero Trust",
            domain="Security & Platform",
            description="mTLS policies, Envoy sidecars, and operational SOPs.",
            created_by=mgr,
        )

        # Verify POSTing oversized upload is rejected cleanly via HTTP POST without storing media
        mgr_client = Client()
        self.assertTrue(mgr_client.login(username="mgr_user", password="MgrPass!2026"))
        big_file = SimpleUploadedFile("giant_recording.mp4", b"0123456789ABCDEF0123456789", content_type="video/mp4")
        with patch("core.services.media_compression.MAX_UPLOAD_BYTES", 16):
            r_big = mgr_client.post(
                f"/workspaces/{ws.id}/sessions/create/",
                {"name": "Giant Upload", "source_type": "manual_upload", "media_file": big_file},
            )
        self.assertEqual(r_big.status_code, 302)
        err_sess = Session.objects.get(workspace=ws, name="Giant Upload")
        self.assertEqual(err_sess.status, "error")
        self.assertIn("750 MB", err_sess.error_message)
        self.assertIsNone(err_sess.primary_media)
        err_sess.delete()

        # 2. Verify automatic multi-part splitting when video duration exceeds chunk threshold (>1h in production)
        split_sess = Session.objects.create(
            workspace=ws,
            name="Full Architecture Deep Dive",
            sme_name="Ananya SRE",
            source_type="manual_upload",
        )
        tmp_dir = tempfile.mkdtemp(prefix="ltss_split_test_")
        mp4_path = os.path.join(tmp_dir, "long_walkthrough.mp4")
        try:
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            out = cv2.VideoWriter(mp4_path, fourcc, 10.0, (320, 240))
            for i in range(50):  # 5.0 seconds @ 10 fps
                frame = np.zeros((240, 320, 3), dtype=np.uint8)
                cv2.rectangle(frame, (10 + i * 3, 20), (140 + i * 3, 180), (60, 140, 250), -1)
                out.write(frame)
            out.release()

            split_parts = compress_and_store_video_with_auto_split(
                split_sess, mp4_path, "long_walkthrough.mp4", max_part_seconds=2
            )
            self.assertGreaterEqual(len(split_parts), 2)
            part_names = list(
                Session.objects.filter(workspace=ws).order_by("id").values_list("name", flat=True)
            )
            self.assertIn("Full Architecture Deep Dive — Part 1", part_names)
            self.assertIn("Full Architecture Deep Dive — Part 2", part_names)
            for part_s in split_parts:
                self.assertIsNotNone(part_s.primary_media)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        # Add segments, frames, docs & assessment for rich modern Course creation
        part1 = split_parts[0]
        # Add required technical frame + an unwanted unreferenced filler frame to test strict curation
        req_frame = CompressedMedia.objects.create(
            session=part1,
            asset_kind="frame",
            filename="frame_01.webp",
            mime_type="image/webp",
            compression_method="webp_zlib",
            original_size_bytes=1200,
            compressed_size_bytes=600,
            timestamp_seconds=1.0,
            data_blob=b"webp",
        )
        unwanted_frame = CompressedMedia.objects.create(
            session=part1,
            asset_kind="frame",
            filename="filler_cam.webp",
            mime_type="image/webp",
            compression_method="webp_zlib",
            original_size_bytes=900,
            compressed_size_bytes=450,
            timestamp_seconds=0.0,
            data_blob=b"cam",
        )
        TranscriptSegment.objects.create(
            session=part1,
            timestamp_seconds=0.0,
            timestamp_formatted="00:00",
            speaker="Ananya SRE",
            text="Envoy sidecars enforce strict mTLS between pods.",
            frame_media=req_frame,
            order_idx=0,
        )
        sop_doc = Document.objects.create(
            workspace=ws,
            session=part1,
            doc_type="SOP",
            title="Technical SOP: Sidecar Rotation",
            content=f"## 1. Purpose, Plain-English Summary & Document Overview\nThis explains mTLS.\n\n## Sidecar Certificate Check\n![Envoy Screen](/media/db/{req_frame.id}/)\nRun `istioctl proxy-status` to verify mTLS sync.\n```bash\nistioctl proxy-status\n```",
            version=1,
        )
        tud_doc = Document.objects.create(
            workspace=ws,
            session=None,
            doc_type="TUD",
            title="Service Mesh TUD",
            content="## Complete Book Map (Table of Contents)\n- Chapter 1: Intro\n\n## Zero Trust Ingress\nAll east-west traffic uses SPIFFE identities.",
            version=1,
        )
        assess = Assessment.objects.create(
            workspace=ws,
            title="Zero Trust Mastery Exam",
            pass_percentage=90,
            questions_json=[
                {
                    "id": 1,
                    "type": "single_choice",
                    "topic": "mTLS",
                    "question": "Which command verifies Envoy mTLS sync?",
                    "options": ["istioctl proxy-status", "rm -rf"],
                    "correct_answer": 0,
                }
            ],
            created_by=mgr,
        )

        # 3. Initial publish creates frozen snapshot + curated technical visuals ONLY + conceptual flashcards (no Purpose/TOC)
        self.assertEqual(mgr_client.post(f"/workspaces/{ws.id}/course/sync/", {"is_published": "true", "push_latest": "true"}).status_code, 302)
        course = Course.objects.get(workspace=ws)
        self.assertTrue(len(course.flashcards_json) >= 1)
        self.assertFalse(any(
            tok in c.get("front", "")
            for c in course.flashcards_json
            for tok in ("Book Map", "Table of Contents", "Document Overview", "Plain-English Summary")
        ))
        self.assertTrue(len((course.audio_overview_script or {}).get("chapters", [])) >= 2)
        # Only req_frame cited in SOP is kept; unwanted_frame is excluded
        gallery_ids = [g["media_id"] for g in course.visual_gallery_json]
        self.assertEqual(gallery_ids, [req_frame.id])

        # Verify prune-frames removes unreferenced/unwanted filler frames cleanly
        self.assertEqual(mgr_client.post(f"/sessions/{part1.id}/prune-frames/").status_code, 302)
        self.assertTrue(CompressedMedia.objects.filter(id=req_frame.id).exists())
        self.assertFalse(CompressedMedia.objects.filter(id=unwanted_frame.id).exists())

        l_client = Client()
        self.assertTrue(l_client.login(username="emp_learner", password="EmpPass!2026"))

        r_audio = l_client.get(f"/courses/{course.id}/?step=course_audio_overview")
        self.assertEqual(r_audio.status_code, 200)
        self.assertContains(r_audio, "Executive Podcast Briefing")

        r_imgs = l_client.get(f"/courses/{course.id}/?step=course_visual_gallery")
        self.assertEqual(r_imgs.status_code, 200)
        self.assertContains(r_imgs, "Required Technical Visuals")

        r_cards = l_client.get(f"/courses/{course.id}/?step=course_flashcards")
        self.assertEqual(r_cards.status_code, 200)
        self.assertContains(r_cards, "Active Recall Flashcards")

        r_vid = l_client.get(f"/courses/{course.id}/?step=sess_{part1.id}_video")
        self.assertEqual(r_vid.status_code, 200)
        self.assertContains(r_vid, "Bite-Sized Micro-Clips (Bit Videos)")

        # 4. Snapshot Freeze Check: Modifying SOP/TUD in Workspace does NOT leak into Learner course until explicit push
        sop_doc.content = "## Unpublished Draft v2\nNEW_UNPUBLISHED_MARKER_TEXT"
        sop_doc.version = 2
        sop_doc.save()

        pending = get_course_pending_updates(course)
        self.assertTrue(pending["has_updates"])

        frozen_resp = l_client.get(f"/courses/{course.id}/?step=sess_{part1.id}_sop")
        self.assertEqual(frozen_resp.status_code, 200)
        self.assertContains(frozen_resp, "Sidecar Certificate Check")
        self.assertNotContains(frozen_resp, "NEW_UNPUBLISHED_MARKER_TEXT")

        # Learner cannot call update-latest (403)
        self.assertEqual(l_client.post(f"/courses/{course.id}/update-latest/").status_code, 403)

        # Manager/SME pushes latest updates -> Learner now sees v2 content
        self.assertEqual(mgr_client.post(f"/courses/{course.id}/update-latest/").status_code, 302)
        updated_resp = l_client.get(f"/courses/{course.id}/?step=sess_{part1.id}_sop")
        self.assertContains(updated_resp, "NEW_UNPUBLISHED_MARKER_TEXT")

        # 5. Mandatory Course Assignment & Tracking Dashboard
        # Learner cannot view tracking or assign courses
        self.assertEqual(l_client.get("/courses/tracking/").status_code, 403)
        self.assertEqual(l_client.post(f"/courses/{course.id}/assign/", {"assignee_ids": [learner.id]}).status_code, 403)

        due_future = (timezone.now() + datetime.timedelta(days=5)).strftime("%Y-%m-%dT%H:%M")
        assign_resp = mgr_client.post(
            f"/courses/{course.id}/assign/",
            {
                "assignee_ids": [learner.id],
                "due_at": due_future,
                "is_mandatory": "true",
                "notes": "Complete Q4 Security Mandatory Training",
            },
        )
        self.assertEqual(assign_resp.status_code, 302)
        assignment = CourseAssignment.objects.get(course=course, assignee=learner)
        self.assertTrue(assignment.is_mandatory)

        # Learner sees mandatory alert banner and card badge
        l_cat = l_client.get("/courses/?filter=mandatory")
        self.assertEqual(l_cat.status_code, 200)
        self.assertContains(l_cat, "Mandatory")
        self.assertContains(l_cat, "Service Mesh Zero Trust")

        # Test overdue state calculation in tracking console
        assignment.due_at = timezone.now() - datetime.timedelta(days=2)
        assignment.save(update_fields=["due_at"])
        trk_overdue = mgr_client.get("/courses/tracking/?status=overdue")
        self.assertEqual(trk_overdue.status_code, 200)
        self.assertContains(trk_overdue, "Overdue")
        self.assertContains(trk_overdue, "Kabir Dev")

        # Passing final exam automatically completes the mandatory assignment
        self.assertEqual(l_client.post(f"/assessments/{assess.id}/", {"q_1": "0"}).status_code, 200)
        assignment.refresh_from_db()
        self.assertIsNotNone(assignment.completed_at)
        trk_done = mgr_client.get("/courses/tracking/?status=completed")
        self.assertContains(trk_done, "Completed")
        self.assertContains(trk_done, "Kabir Dev")

    def test_multilanguage_preferences_translation_dubbing_and_unicode_pdf(self):
        import json
        from core.models import CompressedMedia, TranscriptSegment, TranslationCache
        from core.services.course_builder import build_and_freeze_course_snapshot
        from core.services.i18n_service import (
            _hash_payload,
            normalize_language_code,
            translate_markdown_cached,
        )
        from app.services.export_service import generate_certificate_pdf, markdown_to_pdf

        admin = User.objects.create_superuser("lang_admin", "la@test.com", "AdminPass123!")
        UserProfile.objects.update_or_create(user=admin, defaults={"role": "admin"})
        learner = User.objects.create_user("lang_learner", "ll@test.com", "LearnerPass123!", first_name="Mei Lin")
        UserProfile.objects.update_or_create(user=learner, defaults={"role": "learner"})

        a_client = Client()
        a_client.login(username="lang_admin", password="AdminPass123!")
        l_client = Client()
        l_client.login(username="lang_learner", password="LearnerPass123!")

        # 1. All users (including Learner) can access /preferences/ and switch language; Admin keeps /settings/ RBAC
        self.assertEqual(l_client.get("/preferences/").status_code, 200)
        self.assertEqual(l_client.get("/settings/").status_code, 403)
        self.assertEqual(
            l_client.post("/preferences/language/", {"language": "es", "next": "/courses/"}).status_code,
            302,
        )
        learner.profile.refresh_from_db()
        self.assertEqual(learner.profile.preferred_language, "es")
        self.assertEqual(normalize_language_code("ES-es"), "es")

        # UI strings change for learner now set to Spanish
        cat_es = l_client.get("/courses/")
        self.assertEqual(cat_es.status_code, 200)
        self.assertContains(cat_es, "Cursos Técnicos Estructurados")

        # Admin configures platform default language to French while keeping personal language German
        a_resp = a_client.post(
            "/settings/",
            {"default_language": "fr", "preferred_language": "de"},
        )
        self.assertEqual(a_resp.status_code, 302)
        admin.profile.refresh_from_db()
        self.assertEqual(admin.profile.preferred_language, "de")

        # 2. Seed TranslationCache entries & verify translated SOP/Transcript/Assessment/Course/Subtitles/Dubbing
        ws = Workspace.objects.create(name="Kube Ops", description="Cluster ops", domain="Cloud", created_by=admin)
        sess = Session.objects.create(workspace=ws, name="Pod Debugging", status="transcribed", duration="01:20")
        CompressedMedia.objects.create(
            session=sess,
            asset_kind="video",
            filename="pod.mp4",
            mime_type="video/mp4",
            compression_method="zlib",
            data_blob=b"dummy",
            original_size_bytes=5,
            compressed_size_bytes=5,
        )
        sop_md = "# SOP Pod Debug\nCheck failing containers."
        trans_md = "# Transcript\nInspect pod logs."
        Document.objects.create(workspace=ws, session=sess, doc_type="SOP", title="SOP Pod", content=sop_md, version=1)
        Document.objects.create(workspace=ws, session=sess, doc_type="TRANSCRIPT", title="Trans Pod", content=trans_md, version=1)
        TranscriptSegment.objects.create(
            session=sess, timestamp_seconds=0.0, timestamp_formatted="00:00", speaker="SME", text="Welcome to pod debugging."
        )
        TranscriptSegment.objects.create(
            session=sess, timestamp_seconds=12.0, timestamp_formatted="00:12", speaker="SME", text="Run kubectl logs to inspect failures."
        )

        # Cache Spanish SOP + Transcript + Segments + Course Assets + Assessment
        TranslationCache.objects.create(
            content_hash=_hash_payload(sop_md, prefix="md:sop"),
            target_language="es",
            content_kind="sop",
            translated_text="# SOP Depuración de Pods\nVerifique los contenedores con fallo.",
        )
        TranslationCache.objects.create(
            content_hash=_hash_payload(trans_md, prefix="md:transcript"),
            target_language="es",
            content_kind="transcript",
            translated_text="# Transcripción Maestra\nInspeccione los registros del pod.",
        )
        seg_payload = json.dumps(
            ["Welcome to pod debugging.", "Run kubectl logs to inspect failures."],
            ensure_ascii=False,
        )
        TranslationCache.objects.create(
            content_hash=_hash_payload(seg_payload, prefix="batch:transcript_cues"),
            target_language="es",
            content_kind="transcript_cues",
            translated_text=json.dumps(
                ["Bienvenidos a la depuración de pods.", "Ejecute kubectl logs para inspeccionar fallos."],
                ensure_ascii=False,
            ),
        )
        self.assertIn("Depuración", translate_markdown_cached(sop_md, "es", kind="sop"))

        # WebVTT Subtitles & Synchronized Audio Dub Script for <video>
        vtt_resp = l_client.get(f"/sessions/{sess.id}/subtitles.vtt?lang=es")
        self.assertEqual(vtt_resp.status_code, 200)
        self.assertIn("text/vtt", vtt_resp["Content-Type"])
        vtt_body = vtt_resp.content.decode("utf-8")
        self.assertIn("WEBVTT", vtt_body)
        self.assertIn("Bienvenidos a la depuración de pods.", vtt_body)

        dub_resp = l_client.get(f"/sessions/{sess.id}/dub-script/?lang=es")
        self.assertEqual(dub_resp.status_code, 200)
        dub_data = dub_resp.json()
        self.assertEqual(dub_data["bcp47"], "es-ES")
        self.assertEqual(dub_data["cues"][1]["text"], "Ejecute kubectl logs para inspeccionar fallos.")

        # Course player shows translated SOP & WebVTT track & Voice Dub control
        course = build_and_freeze_course_snapshot(
            Course.objects.create(workspace=ws, title="Kube Course", domain="Cloud", is_published=True),
            updated_by=admin,
            use_ai_study_assets=False,
        )
        player_es = l_client.get(f"/courses/{course.id}/?step=sess_{sess.id}_lesson")
        self.assertEqual(player_es.status_code, 200)
        self.assertContains(player_es, "Depuración de Pods")
        self.assertContains(player_es, f"/sessions/{sess.id}/subtitles.vtt?lang=es")
        self.assertContains(player_es, "Escuchar en Idioma Elegido")

        # Assessment preserves exact numeric answer keys while translating question text
        raw_qs = [
            {
                "id": "q1",
                "type": "single_choice",
                "topic": "Pods",
                "scenario": "",
                "question": "Which command inspects pod logs?",
                "options": ["kubectl logs", "ls -la"],
                "correct_answer": 0,
                "explanation": "kubectl logs reads stdout.",
                "source_ref": "SOP 1",
            }
        ]
        TranslationCache.objects.create(
            content_hash=_hash_payload(json.dumps(raw_qs, ensure_ascii=False), prefix="assessment_q"),
            target_language="es",
            content_kind="assessment_q",
            translated_text=json.dumps(
                [
                    {
                        **raw_qs[0],
                        "question": "¿Qué comando inspecciona los registros del pod?",
                        "options": ["kubectl logs", "ls -la"],
                    }
                ],
                ensure_ascii=False,
            ),
        )
        assess = Assessment.objects.create(workspace=ws, title="Kube Exam", pass_percentage=90, questions_json=raw_qs)
        ex_get = l_client.get(f"/assessments/{assess.id}/")
        self.assertContains(ex_get, "¿Qué comando inspecciona los registros del pod?")
        ex_post = l_client.post(f"/assessments/{assess.id}/", {"q_q1": "0"})
        self.assertEqual(ex_post.status_code, 200)
        self.assertTrue(AssessmentAttempt.objects.filter(assessment=assess, user=learner, passed=True).exists())

        # 3. Non-Latin Unicode PDF & Certificate Generation (Hindi + Japanese + Tamil + Spanish)
        uni_pdf = markdown_to_pdf(
            "तकनीकी मार्गदर्शिका — 日本語ガイド",
            "# सारांश (Overview)\n\nதமிழ் மற்றும் हिन्दी समर्थन।\n\n```bash\nkubectl get pods\n```",
            "Kube Ops",
            "SOP",
            1,
        ).read()
        self.assertTrue(uni_pdf.startswith(b"%PDF"))
        cert_pdf = generate_certificate_pdf(
            learner_name="हरिप्रसाद — 山田太郎",
            course_title="कुबेरनेट्स कोर्स",
            domain="क्लाउड",
            certificate_code="LTSS-UNI-999",
            score_percent=100.0,
            pass_percentage=90,
            issued_date_str="2026-12-05",
            cert_heading="पूर्णता प्रमाणपत्र",
        ).read()
        self.assertTrue(cert_pdf.startswith(b"%PDF"))

        # 4. Indian Language Ordering (Tamil immediately next to English) & Non-Blocking Responsive UI
        from unittest.mock import patch
        from app.config import set_setting
        from core.services.i18n_service import SUPPORTED_LANGUAGES

        codes = [x["code"] for x in SUPPORTED_LANGUAGES]
        self.assertEqual(codes[0], "en")
        self.assertEqual(codes[1], "ta")
        for ind_code in ("hi", "te", "kn", "ml", "mr", "bn", "gu", "pa", "or", "ur"):
            self.assertIn(ind_code, codes)

        # Switch learner to Tamil and verify non-blocking <40ms HTML responses even when API key is set & uncached
        set_setting("gemini_api_key", "AIzaFakeKeyForResponsivenessTest")
        try:
            with patch("core.views.prewarm_language_switch_async"), \
                 patch("core.views.prewarm_course_translations_async"), \
                 patch("app.services.gemini_service.call_gemini_rest") as mock_llm:
                sw = l_client.post("/preferences/language/", {"language": "ta", "next": "/courses/"})
                self.assertEqual(sw.status_code, 302)
                mock_llm.assert_not_called()

                cat_ta = l_client.get("/courses/")
                self.assertEqual(cat_ta.status_code, 200)
                self.assertContains(cat_ta, "ltssTopProgressBeam")
                self.assertContains(cat_ta, "ltssMiniNavCapsule")
                self.assertContains(cat_ta, "கட்டமைக்கப்பட்ட தொழில்நுட்ப பாடநெறிகள்")
                self.assertContains(cat_ta, "/i18n/hydrate/catalog/")
                mock_llm.assert_not_called()

                player_ta = l_client.get(f"/courses/{course.id}/?step=sess_{sess.id}_lesson")
                self.assertEqual(player_ta.status_code, 200)
                self.assertContains(player_ta, "தமிழில் மொழிபெயர்க்கிறது...")
                self.assertContains(player_ta, f"/i18n/hydrate/course/{course.id}/")
                mock_llm.assert_not_called()

                # Course progression ("Mark Complete & Next") must stay instant & non-blocking
                prog_resp = l_client.post(
                    f"/courses/{course.id}/step/complete/",
                    {"step_key": f"sess_{sess.id}_lesson"},
                )
                self.assertEqual(prog_resp.status_code, 302)
                mock_llm.assert_not_called()

            # Async hydration endpoint completes cleanly and returns JSON payload
            with patch("app.services.gemini_service.call_gemini_rest", return_value=("[]", "gemini-flash-lite-latest")):
                hyd_cat = l_client.post("/i18n/hydrate/catalog/")
                self.assertEqual(hyd_cat.status_code, 200)
                self.assertTrue(hyd_cat.json()["success"])
                hyd_crs = l_client.post(f"/i18n/hydrate/course/{course.id}/?step=sess_{sess.id}_lesson")
                self.assertEqual(hyd_crs.status_code, 200)
                self.assertTrue(hyd_crs.json()["success"])
        finally:
            set_setting("gemini_api_key", "")
