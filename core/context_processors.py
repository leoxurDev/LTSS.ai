from django.contrib.auth import get_user_model
from core.permissions import ROLE_LABELS, get_user_permissions
from core.services.i18n_service import (
    SUPPORTED_LANGUAGES,
    get_active_language_code,
    get_language_meta,
    get_ui_strings,
)

User = get_user_model()


def ltss_permissions(request):
    perms = get_user_permissions(request.user)
    active_lang = get_active_language_code(getattr(request, "user", None), request)
    return {
        "perms": perms,
        "role_labels": ROLE_LABELS,
        "has_superuser": User.objects.filter(is_superuser=True).exists(),
        "active_lang": active_lang,
        "active_lang_meta": get_language_meta(active_lang),
        "supported_languages": SUPPORTED_LANGUAGES,
        "ui": get_ui_strings(active_lang),
    }
