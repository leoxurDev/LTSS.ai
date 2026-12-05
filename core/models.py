import uuid
from django.conf import settings
from django.db import models


ROLE_CHOICES = [
    ("admin", "Administrator"),
    ("manager", "Manager"),
    ("lead", "Tech Lead"),
    ("sre", "SRE"),
    ("sme", "SME"),
    ("learner", "Learner (Course Portal)"),
    ("readonly", "Read-Only User"),
]


class UserProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    role = models.CharField(max_length=24, choices=ROLE_CHOICES, default="readonly")
    job_title = models.CharField(max_length=120, blank=True, default="")
    preferred_language = models.CharField(max_length=16, default="en")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()})"


class Workspace(models.Model):
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    domain = models.CharField(max_length=120, default="General Enterprise")
    sme_default_email = models.EmailField(max_length=180, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="workspaces",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return self.name


class Session(models.Model):
    SOURCE_CHOICES = [
        ("manual_upload", "Local Video / Audio Upload"),
        ("gdrive", "Google Drive"),
        ("sharepoint", "SharePoint / OneDrive"),
        ("url", "Direct / Streaming Video URL"),
    ]
    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("uploading", "Downloading & Compressing Media"),
        ("uploaded", "Uploaded & Compressed in DB"),
        ("processing", "AI Processing"),
        ("transcribed", "Transcribed"),
        ("completed", "Completed"),
        ("pending_approval", "Pending Approval"),
        ("approved", "Approved"),
        ("changes_requested", "Changes Requested"),
        ("error", "Error"),
    ]

    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="sessions"
    )
    name = models.CharField(max_length=250)
    duration = models.CharField(max_length=60, default="Auto-detect")
    sme_name = models.CharField(max_length=150, blank=True, default="")
    sme_email = models.EmailField(max_length=180, blank=True, default="")
    source_type = models.CharField(
        max_length=32, choices=SOURCE_CHOICES, default="manual_upload"
    )
    source_url = models.TextField(blank=True, default="")
    file_name = models.CharField(max_length=255, blank=True, default="")
    original_size_bytes = models.BigIntegerField(default=0)
    compressed_size_bytes = models.BigIntegerField(default=0)
    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default="draft")
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return f"{self.workspace.name} / {self.name}"

    @property
    def has_video_blob(self) -> bool:
        return self.media_assets.filter(asset_kind__in=["video", "audio"]).exists()

    @property
    def primary_media(self):
        return self.media_assets.filter(asset_kind__in=["video", "audio"]).first()

    @property
    def storage_savings_percent(self) -> float:
        if self.original_size_bytes > 0 and self.compressed_size_bytes > 0:
            saved = max(0, self.original_size_bytes - self.compressed_size_bytes)
            return round((saved / self.original_size_bytes) * 100.0, 1)
        return 0.0


class CompressedMedia(models.Model):
    """Stores uploaded videos/audio and extracted visual frames compressed directly in DB."""

    ASSET_KIND_CHOICES = [
        ("video", "Video"),
        ("audio", "Audio"),
        ("frame", "Extracted Keyframe"),
    ]
    COMPRESSION_CHOICES = [
        ("ffmpeg_h264", "FFmpeg H.264 Compact MP4"),
        ("ffmpeg_h264_zlib", "FFmpeg H.264 + Zlib"),
        ("zlib", "Zlib Binary Compression"),
        ("webp_zlib", "WebP Q72 + Zlib"),
    ]

    session = models.ForeignKey(
        Session, on_delete=models.CASCADE, related_name="media_assets"
    )
    asset_kind = models.CharField(max_length=16, choices=ASSET_KIND_CHOICES, default="video")
    filename = models.CharField(max_length=255)
    mime_type = models.CharField(max_length=120, default="video/mp4")
    compression_method = models.CharField(
        max_length=32, choices=COMPRESSION_CHOICES, default="zlib"
    )
    original_size_bytes = models.BigIntegerField(default=0)
    compressed_size_bytes = models.BigIntegerField(default=0)
    timestamp_seconds = models.FloatField(null=True, blank=True)
    data_blob = models.BinaryField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["asset_kind", "timestamp_seconds", "id"]
        verbose_name = "Compressed DB Media Asset"
        verbose_name_plural = "Compressed DB Media Assets"

    def __str__(self):
        return f"{self.filename} ({self.asset_kind}, {self.savings_percent}% saved)"

    @property
    def savings_percent(self) -> float:
        if self.original_size_bytes > 0:
            saved = max(0, self.original_size_bytes - self.compressed_size_bytes)
            return round((saved / self.original_size_bytes) * 100.0, 1)
        return 0.0


class TranscriptSegment(models.Model):
    session = models.ForeignKey(
        Session, on_delete=models.CASCADE, related_name="transcript_segments"
    )
    timestamp_seconds = models.FloatField(default=0.0)
    timestamp_formatted = models.CharField(max_length=24, default="00:00")
    speaker = models.CharField(max_length=100, default="Speaker")
    text = models.TextField()
    frame_media = models.ForeignKey(
        CompressedMedia, null=True, blank=True, on_delete=models.SET_NULL
    )
    image_path = models.TextField(blank=True, default="")
    order_idx = models.IntegerField(default=0)

    class Meta:
        ordering = ["order_idx", "timestamp_seconds", "id"]

    def __str__(self):
        return f"[{self.timestamp_formatted}] {self.speaker}"


class Document(models.Model):
    DOC_TYPE_CHOICES = [
        ("TRANSCRIPT", "Master Transcript"),
        ("SOP", "Technical Standard Operating Procedure"),
        ("TUD", "Technical Understanding Document"),
    ]
    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("pending_approval", "Pending Approval"),
        ("approved", "Approved"),
        ("changes_requested", "Changes Requested"),
    ]

    workspace = models.ForeignKey(
        Workspace,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="documents",
    )
    session = models.ForeignKey(
        Session,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="documents",
    )
    doc_type = models.CharField(max_length=24, choices=DOC_TYPE_CHOICES)
    title = models.CharField(max_length=255)
    content = models.TextField()
    version = models.IntegerField(default=1)
    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default="draft")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return f"{self.doc_type} v{self.version}: {self.title}"


class Revision(models.Model):
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="revisions"
    )
    version = models.IntegerField()
    content = models.TextField()
    author = models.CharField(max_length=120, default="System")
    change_summary = models.TextField(blank=True, default="")
    diff_content = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version", "-id"]

    def __str__(self):
        return f"{self.document.title} (v{self.version})"


class ApprovalRequest(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("approved", "Approved"),
        ("changes_requested", "Changes Requested"),
    ]

    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="approval_requests"
    )
    workspace = models.ForeignKey(
        Workspace,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="approval_requests",
    )
    session = models.ForeignKey(
        Session,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="approval_requests",
    )
    token = models.CharField(
        max_length=100, unique=True, default=uuid.uuid4
    )
    sme_email = models.EmailField(max_length=180)
    sme_name = models.CharField(max_length=150, blank=True, default="")
    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default="pending")
    comments = models.TextField(blank=True, default="")
    requested_by = models.CharField(max_length=120, default="System")
    requested_at = models.DateTimeField(auto_now_add=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-requested_at", "-id"]

    def __str__(self):
        return f"{self.document.title} -> {self.sme_email} ({self.status})"


class SystemSetting(models.Model):
    """Stores Gemini/SMTP settings cleanly in Django database."""

    key = models.CharField(max_length=100, primary_key=True)
    value = models.TextField(null=True, blank=True)
    is_secret = models.BooleanField(default=False)

    class Meta:
        verbose_name = "System Setting"
        verbose_name_plural = "System Settings"

    def __str__(self):
        return self.key



class Assessment(models.Model):
    """Technical mastery assessment synthesized from Video Transcripts, SOPs, and TUD."""

    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="assessments"
    )
    session = models.ForeignKey(
        Session,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assessments",
    )
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    pass_percentage = models.IntegerField(default=90)
    questions_json = models.JSONField(default=list)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_assessments",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.title} ({len(self.questions_json)} Qs, Pass: {self.pass_percentage}%)"

    @property
    def question_count(self) -> int:
        return len(self.questions_json or [])


class AssessmentAttempt(models.Model):
    """Stores each user's submitted assessment attempt and >= 90% pass/fail grade."""

    assessment = models.ForeignKey(
        Assessment, on_delete=models.CASCADE, related_name="attempts"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assessment_attempts",
    )
    answers_json = models.JSONField(default=dict)
    score_percent = models.FloatField(default=0.0)
    correct_count = models.IntegerField(default=0)
    total_count = models.IntegerField(default=0)
    passed = models.BooleanField(default=False)
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-submitted_at", "-id"]

    def __str__(self):
        return f"{self.user.username} -> {self.assessment.title}: {self.score_percent}% ({'PASS' if self.passed else 'FAIL'})"


class WorkspaceChatThread(models.Model):
    """Persistent Ask Workspace AI conversation thread per user and workspace."""

    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="chat_threads"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="workspace_chat_threads",
    )
    title = models.CharField(max_length=200, default="New Workspace Chat")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return f"{self.workspace.name} | {self.user.username}: {self.title}"


class WorkspaceChatMessage(models.Model):
    """Single message within a persistent Ask Workspace AI chat thread."""

    ROLE_CHOICES = [
        ("user", "User"),
        ("assistant", "Assistant"),
    ]

    thread = models.ForeignKey(
        WorkspaceChatThread, on_delete=models.CASCADE, related_name="messages"
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    content = models.TextField()
    model_used = models.CharField(max_length=120, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"[{self.role}] {self.content[:60]}"


class Course(models.Model):
    """Learner-facing structured training course built from an explicit frozen Workspace snapshot."""

    workspace = models.OneToOneField(
        Workspace, on_delete=models.CASCADE, related_name="course"
    )
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    domain = models.CharField(max_length=120, default="General Enterprise")
    estimated_minutes = models.IntegerField(default=30)
    is_published = models.BooleanField(default=True)
    curriculum_snapshot = models.JSONField(default=list, blank=True)
    flashcards_json = models.JSONField(default=list, blank=True)
    audio_overview_script = models.JSONField(default=dict, blank=True)
    visual_gallery_json = models.JSONField(default=list, blank=True)
    snapshot_updated_at = models.DateTimeField(null=True, blank=True)
    snapshot_updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="course_snapshots",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_courses",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return f"Course: {self.title}"


class CourseProgress(models.Model):
    """Per-user step-by-step completion progress inside a Course."""

    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="progress_records"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="course_progress",
    )
    completed_steps = models.JSONField(default=list)
    current_step = models.CharField(max_length=80, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("course", "user")

    def __str__(self):
        return f"{self.user.username} -> {self.course.title} ({len(self.completed_steps)} steps)"


class CourseCertificate(models.Model):
    """Verified completion certificate unlocked when a learner passes the course's final assessment."""

    certificate_code = models.CharField(max_length=40, unique=True)
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="certificates"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="course_certificates",
    )
    assessment_attempt = models.ForeignKey(
        AssessmentAttempt, null=True, blank=True, on_delete=models.SET_NULL
    )
    score_percent = models.FloatField(default=0.0)
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("course", "user")
        ordering = ["-issued_at", "-id"]

    def __str__(self):
        return f"{self.certificate_code} - {self.user.username} ({self.course.title})"


class CourseAssignment(models.Model):
    """Mandatory or assigned course enrollment with due date tracking by Managers and SMEs."""

    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="assignments"
    )
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="course_assignments",
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_courses_given",
    )
    due_at = models.DateTimeField()
    is_mandatory = models.BooleanField(default=True)
    notes = models.TextField(blank=True, default="")
    assigned_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ("course", "assignee")
        ordering = ["due_at", "-assigned_at"]

    def __str__(self):
        tag = "Mandatory" if self.is_mandatory else "Assigned"
        return f"{tag}: {self.course.title} -> {self.assignee.username}"


class TranslationCache(models.Model):
    """Persistent DB cache for localized transcripts, SOPs, TUDs, assessments, and course assets."""

    content_hash = models.CharField(max_length=64, db_index=True)
    target_language = models.CharField(max_length=16, db_index=True)
    content_kind = models.CharField(max_length=40, default="markdown")
    translated_text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("content_hash", "target_language")
        ordering = ["-updated_at"]

    def __str__(self):
        return f"[{self.target_language}] {self.content_kind} ({self.content_hash[:10]})"
