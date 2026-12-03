import os
import shutil
import tempfile
from unittest.mock import patch

import cv2
import numpy as np
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from core.models import (
    Assessment,
    AssessmentAttempt,
    CompressedMedia,
    Document,
    Revision,
    Session,
    UserProfile,
    Workspace,
)
from core.services.media_compression import extract_and_compress_frames_to_db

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

        r_demo = lead_client.post(f"/workspaces/{ws.id}/sessions/demo/")
        self.assertEqual(r_demo.status_code, 302)
        sess = Session.objects.get(workspace=ws)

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
