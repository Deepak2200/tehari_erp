"""Audit trail: records every create/update of business records with the acting user."""
import contextvars
import json

from django.db.models.signals import post_save
from django.dispatch import receiver
from django.forms.models import model_to_dict

_current_user = contextvars.ContextVar("current_user", default=None)

AUDITED = {
    "Party", "Item", "PurchaseOrder", "Weighment", "Lot", "Grn", "Inspection", "Recipe", "ProductionOrder",
    "ProductionBatch", "SalesOrder", "Dispatch", "TallyOutbox", "Spec", "SpecParameter", "Receipt", "Expense", "StockCount", "CostSetting", "SupplierClaim", "PurchaseBill", "Asset", "MaintenanceOrder", "PMSchedule", "Quotation", "SalesReturn", "CreditNote", "SupplierReturn",
}


class CurrentUserMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _current_user.set(getattr(request, "user", None))
        try:
            return self.get_response(request)
        finally:
            _current_user.reset(token)


def set_current_user(user):
    """For scripts/tests that run outside a request."""
    return _current_user.set(user)


@receiver(post_save)
def audit_save(sender, instance, created, **kwargs):
    if sender.__name__ not in AUDITED:
        return
    from .models import AuditLog
    user = _current_user.get()
    if user is not None and not getattr(user, "is_authenticated", False):
        user = None
    detail = json.loads(json.dumps(model_to_dict(instance), default=str))
    AuditLog.objects.create(user=user, entity=sender.__name__, entity_id=instance.pk,
                            action="create" if created else "update", detail=detail)
