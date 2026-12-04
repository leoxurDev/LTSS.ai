from functools import wraps
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect

ROLE_LABELS = {
    "admin": "Administrator",
    "manager": "Manager",
    "lead": "Tech Lead",
    "sre": "SRE",
    "sme": "SME",
    "learner": "Learner (Course Portal)",
    "readonly": "Read-Only User",
}


def get_user_role(user) -> str:
    if not user or not getattr(user, "is_authenticated", False):
        return "readonly"
    if getattr(user, "is_superuser", False):
        return "admin"
    profile = getattr(user, "profile", None)
    if profile and profile.role in ROLE_LABELS:
        return profile.role
    return "readonly"


def get_user_permissions(user) -> dict:
    role = get_user_role(user)
    is_super = bool(user and getattr(user, "is_authenticated", False) and user.is_superuser)
    return {
        "role": role,
        "role_label": ROLE_LABELS.get(role, role.title()),
        "is_superuser": is_super,
        "is_learner": role == "learner",
        "is_readonly": role == "readonly",
        "can_access_workspaces": role != "learner",
        "can_access_courses": bool(user and getattr(user, "is_authenticated", False)),
        "can_publish_course": role in {"admin", "manager", "lead", "sre", "sme"},
        "can_assign_courses": role in {"admin", "manager", "lead", "sre", "sme"},
        "can_track_courses": role in {"admin", "manager", "lead", "sre", "sme"},
        "can_create_workspace": role in {"admin", "manager", "lead"},
        "can_create_session": role in {"admin", "manager", "lead", "sre"},
        "can_upload_video": role in {"admin", "manager", "lead", "sre"},
        "can_process_ai": role in {"admin", "manager", "lead", "sre"},
        "can_generate_tud": role in {"admin", "manager", "lead", "sre"},
        "can_generate_sop": role in {"admin", "manager", "lead", "sre"},
        "can_edit_docs": role in {"admin", "manager", "lead", "sre", "sme"},
        "can_use_copilot": role in {"admin", "manager", "lead", "sre", "sme"},
        "can_request_approval": role in {"admin", "manager", "lead", "sre", "sme"},
        "can_approve": role in {"admin", "manager", "lead", "sme"},
        "can_manage_assessments": role in {"admin", "manager", "lead", "sre", "sme"},
        "can_view_answer_key": role in {"admin", "manager", "lead", "sme"} or is_super,
        "can_take_assessments": bool(user and getattr(user, "is_authenticated", False)),
        "can_manage_settings": role == "admin" or is_super,
        "can_access_django_admin": is_super or (user and getattr(user, "is_staff", False)),
    }


def require_permission(perm_key: str, json_error: bool = False):
    """Decorator enforcing authenticated RBAC permission cleanly."""

    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                if json_error:
                    return JsonResponse({"success": False, "error": "Authentication required"}, status=401)
                return redirect(f"/login/?next={request.path}")
            perms = get_user_permissions(request.user)
            if not perms.get(perm_key, False):
                msg = f"Access denied for role '{perms['role_label']}' (requires permission: {perm_key})."
                if json_error:
                    return JsonResponse({"success": False, "error": msg}, status=403)
                return HttpResponseForbidden(msg)
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator
