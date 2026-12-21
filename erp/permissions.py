from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

ROLES = ["Security", "Stores", "Purchase", "QC", "Production", "Sales", "Dispatch", "Maintenance", "Finance", "Management"]


def role_required(*groups):
    """Superusers and Management always pass; others need one of the listed groups."""
    allowed = set(groups) | {"Management"}

    def deco(view):
        @login_required
        @wraps(view)
        def wrapper(request, *a, **k):
            u = request.user
            if u.is_superuser or u.groups.filter(name__in=allowed).exists():
                return view(request, *a, **k)
            raise PermissionDenied
        return wrapper
    return deco
