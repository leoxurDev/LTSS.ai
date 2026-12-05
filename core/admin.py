from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.utils.html import format_html
from core.models import (
    ApprovalRequest,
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
    SystemSetting,
    TranscriptSegment,
    TranslationCache,
    UserProfile,
    Workspace,
    WorkspaceChatMessage,
    WorkspaceChatThread,
)

User = get_user_model()

admin.site.site_header = "LTSS.ai Superuser Administration"
admin.site.site_title = "LTSS.ai Django Admin"
admin.site.index_title = "Workspaces, RBAC, Compressed DB Media & AI Settings"


class UserProfileInline(admin.StackedInline):
    model = UserProfile
    can_delete = False
    verbose_name_plural = "LTSS Role Profile"


class CustomUserAdmin(BaseUserAdmin):
    inlines = (UserProfileInline,)
    list_display = ("username", "email", "first_name", "get_ltss_role", "is_staff", "is_superuser", "is_active")

    @admin.display(description="LTSS Role")
    def get_ltss_role(self, obj):
        if obj.is_superuser:
            return "Superuser / Admin"
        prof = getattr(obj, "profile", None)
        return prof.get_role_display() if prof else "Read-Only User"


admin.site.unregister(User)
admin.site.register(User, CustomUserAdmin)


@admin.register(Workspace)
class WorkspaceAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "domain", "sme_default_email", "created_by", "updated_at")
    search_fields = ("name", "domain", "sme_default_email")
    list_filter = ("domain",)


@admin.register(Session)
class SessionAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "name",
        "workspace",
        "source_type",
        "status",
        "original_kb",
        "compressed_kb",
        "savings_badge",
        "updated_at",
    )
    list_filter = ("status", "source_type", "workspace")
    search_fields = ("name", "sme_name", "sme_email", "file_name")

    @admin.display(description="Raw Size")
    def original_kb(self, obj):
        return f"{round(obj.original_size_bytes / 1024, 1)} KB"

    @admin.display(description="DB Compressed")
    def compressed_kb(self, obj):
        return f"{round(obj.compressed_size_bytes / 1024, 1)} KB"

    @admin.display(description="Saved")
    def savings_badge(self, obj):
        return f"{obj.storage_savings_percent}%"


@admin.register(CompressedMedia)
class CompressedMediaAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "session",
        "asset_kind",
        "filename",
        "compression_method",
        "orig_size",
        "comp_size",
        "savings",
        "created_at",
    )
    list_filter = ("asset_kind", "compression_method")
    search_fields = ("filename", "session__name")
    readonly_fields = ("original_size_bytes", "compressed_size_bytes", "created_at")
    exclude = ("data_blob",)

    @admin.display(description="Original")
    def orig_size(self, obj):
        return f"{round(obj.original_size_bytes / 1024, 1)} KB"

    @admin.display(description="Compressed DB")
    def comp_size(self, obj):
        return f"{round(obj.compressed_size_bytes / 1024, 1)} KB"

    @admin.display(description="Ratio Saved")
    def savings(self, obj):
        return format_html("<strong>{}%</strong>", obj.savings_percent)


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("id", "doc_type", "title", "workspace", "session", "version", "status", "updated_at")
    list_filter = ("doc_type", "status", "workspace")
    search_fields = ("title", "content")


@admin.register(Revision)
class RevisionAdmin(admin.ModelAdmin):
    list_display = ("id", "document", "version", "author", "created_at")
    list_filter = ("author",)
    search_fields = ("document__title", "change_summary")


@admin.register(TranscriptSegment)
class TranscriptSegmentAdmin(admin.ModelAdmin):
    list_display = ("id", "session", "timestamp_formatted", "speaker", "frame_media")
    list_filter = ("session",)
    search_fields = ("speaker", "text")


@admin.register(ApprovalRequest)
class ApprovalRequestAdmin(admin.ModelAdmin):
    list_display = ("id", "document", "sme_email", "status", "requested_by", "requested_at", "responded_at")
    list_filter = ("status",)
    search_fields = ("sme_email", "sme_name", "document__title")


@admin.register(Assessment)
class AssessmentAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "workspace", "pass_percentage", "question_count", "created_by", "created_at")
    list_filter = ("workspace", "pass_percentage")
    search_fields = ("title", "description")


@admin.register(AssessmentAttempt)
class AssessmentAttemptAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "assessment", "score_percent", "correct_count", "total_count", "passed", "submitted_at")
    list_filter = ("passed", "assessment")
    search_fields = ("user__username", "assessment__title")


@admin.register(SystemSetting)
class SystemSettingAdmin(admin.ModelAdmin):
    list_display = ("key", "masked_value", "is_secret")
    list_filter = ("is_secret",)
    search_fields = ("key",)

    @admin.display(description="Value")
    def masked_value(self, obj):
        if obj.is_secret and obj.value:
            return obj.value[:4] + "••••••••"
        return obj.value or ""


@admin.register(WorkspaceChatThread)
class WorkspaceChatThreadAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "workspace", "user", "updated_at")
    list_filter = ("workspace", "user")
    search_fields = ("title", "workspace__name", "user__username")


@admin.register(WorkspaceChatMessage)
class WorkspaceChatMessageAdmin(admin.ModelAdmin):
    list_display = ("id", "thread", "role", "model_used", "created_at")
    list_filter = ("role",)
    search_fields = ("content", "thread__title")


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "workspace", "domain", "estimated_minutes", "is_published", "updated_at")
    list_filter = ("is_published", "domain")
    search_fields = ("title", "description", "workspace__name")


@admin.register(CourseProgress)
class CourseProgressAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "course", "current_step", "updated_at")
    list_filter = ("course",)
    search_fields = ("user__username", "course__title")


@admin.register(CourseCertificate)
class CourseCertificateAdmin(admin.ModelAdmin):
    list_display = ("certificate_code", "user", "course", "score_percent", "issued_at")
    list_filter = ("course",)
    search_fields = ("certificate_code", "user__username", "course__title")


@admin.register(CourseAssignment)
class CourseAssignmentAdmin(admin.ModelAdmin):
    list_display = ("id", "course", "assignee", "is_mandatory", "due_at", "completed_at", "assigned_by")
    list_filter = ("is_mandatory", "course")
    search_fields = ("course__title", "assignee__username", "assigned_by__username")


@admin.register(TranslationCache)
class TranslationCacheAdmin(admin.ModelAdmin):
    list_display = ("id", "target_language", "content_kind", "content_hash", "updated_at")
    list_filter = ("target_language", "content_kind")
    search_fields = ("content_hash", "translated_text")
