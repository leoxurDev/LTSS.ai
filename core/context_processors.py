from django.contrib.auth import get_user_model
from core.permissions import ROLE_LABELS, get_user_permissions

User = get_user_model()


def ltss_permissions(request):
    perms = get_user_permissions(request.user)
    return {
        "perms": perms,
        "role_labels": ROLE_LABELS,
        "has_superuser": User.objects.filter(is_superuser=True).exists(),
    }
