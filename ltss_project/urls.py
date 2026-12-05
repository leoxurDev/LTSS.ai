from django.contrib import admin
from django.urls import path
from core import views

urlpatterns = [
    path("admin/", admin.site.urls),
    # Auth & first-run superuser setup (zero demo passwords)
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("setup-superuser/", views.setup_superuser_view, name="setup_superuser"),
    # Home & Workspaces (with /applications/ aliases for compatibility)
    path("", views.dashboard, name="dashboard"),
    path("workspaces/", views.dashboard, name="workspaces"),
    path("applications/", views.dashboard, name="applications"),
    path("workspaces/create/", views.create_workspace, name="create_workspace"),
    path("applications/create/", views.create_workspace),
    path("workspaces/<int:workspace_id>/", views.workspace_detail, name="workspace_detail"),
    path("applications/<int:workspace_id>/", views.workspace_detail),
    path("workspaces/<int:workspace_id>/delete/", views.delete_workspace, name="delete_workspace"),
    path("applications/<int:workspace_id>/delete/", views.delete_workspace),
    # TUD Topic Extraction & Generation
    path("workspaces/<int:workspace_id>/topics/", views.extract_workspace_topics, name="extract_topics"),
    path("applications/<int:workspace_id>/topics/", views.extract_workspace_topics),
    path("workspaces/<int:workspace_id>/copilot/", views.workspace_copilot_api, name="workspace_copilot"),
    path("workspaces/<int:workspace_id>/copilot/threads/", views.workspace_chat_threads_api, name="workspace_chat_threads"),
    path("workspaces/<int:workspace_id>/copilot/threads/<int:thread_id>/", views.workspace_chat_thread_detail_api, name="workspace_chat_thread_detail"),
    path("workspaces/<int:workspace_id>/copilot/threads/<int:thread_id>/delete/", views.workspace_chat_thread_delete_api, name="workspace_chat_thread_delete"),
    path("applications/<int:workspace_id>/copilot/", views.workspace_copilot_api),
    path("workspaces/<int:workspace_id>/generate-tud/", views.generate_workspace_tud, name="generate_tud"),
    path("applications/<int:workspace_id>/generate-sud/", views.generate_workspace_tud),
    # Assessments & Certifications
    path("workspaces/<int:workspace_id>/assessments/generate/", views.generate_workspace_assessment_view, name="generate_assessment"),
    path("assessments/<int:assessment_id>/", views.take_assessment_view, name="take_assessment"),
    path("assessments/<int:assessment_id>/answer-key/", views.assessment_answer_key_view, name="assessment_answer_key"),
    path("assessments/<int:assessment_id>/answer-key/export/<str:fmt>/", views.export_assessment_answer_key, name="export_answer_key"),
    path("assessments/<int:assessment_id>/delete/", views.delete_assessment_view, name="delete_assessment"),
    # Dedicated Learner Course Academy, Snapshot Sync, Tracking & Completion Certificates
    path("courses/", views.courses_catalog_view, name="courses_catalog"),
    path("courses/tracking/", views.course_tracking_view, name="course_tracking"),
    path("courses/assignments/<int:assignment_id>/delete/", views.delete_course_assignment_view, name="delete_course_assignment"),
    path("workspaces/<int:workspace_id>/course/sync/", views.sync_workspace_course_view, name="sync_workspace_course"),
    path("courses/<int:course_id>/", views.course_player_view, name="course_player"),
    path("courses/<int:course_id>/update-latest/", views.publish_latest_course_data_view, name="publish_latest_course_data"),
    path("courses/<int:course_id>/assign/", views.assign_course_view, name="assign_course"),
    path("courses/<int:course_id>/step/complete/", views.complete_course_step_view, name="complete_course_step"),
    path("courses/<int:course_id>/certificate/", views.course_certificate_view, name="course_certificate"),
    path("courses/<int:course_id>/certificate/pdf/", views.export_course_certificate_pdf, name="export_course_certificate_pdf"),
    # Sessions & DB Compressed Upload
    path("workspaces/<int:workspace_id>/sessions/create/", views.create_session, name="create_session"),
    path("applications/<int:workspace_id>/sessions/create/", views.create_session),
    path("sessions/<int:session_id>/", views.session_detail, name="session_detail"),
    path("sessions/<int:session_id>/upload-media/", views.upload_session_media, name="upload_session_media"),
    path("sessions/<int:session_id>/process/", views.process_session_ai, name="process_session_ai"),
    path("sessions/<int:session_id>/refine-transcript/", views.refine_session_transcript, name="refine_transcript"),
    path("sessions/<int:session_id>/progress/", views.session_progress, name="session_progress"),
    path("sessions/<int:session_id>/generate-sop/", views.generate_session_sop, name="generate_session_sop"),
    path("sessions/<int:session_id>/enrich-sop/", views.enrich_session_sop, name="enrich_session_sop"),
    path("sessions/<int:session_id>/subtitles.vtt", views.session_subtitles_vtt, name="session_subtitles_vtt"),
    path("sessions/<int:session_id>/dub-script/", views.session_dub_script_api, name="session_dub_script"),
    path("sessions/<int:session_id>/prune-frames/", views.prune_session_unreferenced_frames, name="prune_session_frames"),
    path("sessions/<int:session_id>/delete/", views.delete_session, name="delete_session"),
    # Compressed DB Media Streaming & Curation (Video + Frames)
    path("media/db/<int:media_id>/", views.serve_compressed_media, name="serve_compressed_media"),
    path("media/db/<int:media_id>/delete/", views.delete_compressed_media, name="delete_compressed_media"),
    # Document Actions (Edit, Copilot, Export, SME Approval)
    path("documents/<int:doc_id>/update/", views.update_document, name="update_document"),
    path("documents/<int:doc_id>/copilot/", views.copilot_edit_document, name="copilot_edit_document"),
    path("documents/<int:doc_id>/export/<str:fmt>/", views.export_document, name="export_document"),
    path("documents/<int:doc_id>/request-approval/", views.request_document_approval, name="request_approval"),
    path("review/<str:token>/", views.sme_review_view, name="sme_review"),
    # User Language & Profile Preferences (All Roles: Admin -> Learner)
    path("preferences/", views.preferences_view, name="preferences"),
    path("preferences/language/", views.set_language_preference_api, name="set_language_preference"),
    # Fast Parallel Async Hydration APIs for Instant Non-Blocking Language Switches
    path("i18n/hydrate/catalog/", views.hydrate_catalog_i18n_api, name="hydrate_catalog_i18n"),
    path("i18n/hydrate/course/<int:course_id>/", views.hydrate_course_i18n_api, name="hydrate_course_i18n"),
    path("i18n/hydrate/session/<int:session_id>/", views.hydrate_session_i18n_api, name="hydrate_session_i18n"),
    path("i18n/hydrate/workspace/<int:workspace_id>/", views.hydrate_workspace_i18n_api, name="hydrate_workspace_i18n"),
    # Settings & User RBAC
    path("settings/", views.settings_view, name="settings"),
    path("settings/gemini-models/", views.fetch_gemini_models_api, name="fetch_gemini_models"),
    path("settings/test-gemini/", views.test_gemini_api, name="test_gemini"),
    path("settings/test-smtp/", views.test_smtp_api, name="test_smtp"),
    path("settings/users/create/", views.create_user_view, name="create_user"),
    path("settings/users/<int:user_id>/role/", views.update_user_role_view, name="update_user_role"),
    path("settings/users/<int:user_id>/delete/", views.delete_user_view, name="delete_user"),
]
