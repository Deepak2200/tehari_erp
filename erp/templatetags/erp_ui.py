from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe

register = template.Library()

GOOD = {"released", "approved", "closed", "posted", "matched", "settled", "credited", "confirmed", "converted", "done", "ok", "active", "pass", "passed"}
WARN = {"quarantine", "pending", "open", "partial", "partly dispatched", "submitted", "needs_approval", "needs approval", "registered", "running",
        "planned", "decided", "draft", "mismatch", "credit hold", "credit_hold", "held", "hold", "pending qc", "restock"}
BAD = {"rejected", "failed", "cancelled", "breakdown", "dispose", "disposal", "expired", "variance"}
INFO = {"preventive", "return", "replace", "tally", "manual", "receipt", "production"}


@register.filter
def badge(text):
    """Turns plain status words into coloured pills; leaves everything else untouched."""
    t = str(text)
    k = t.strip().lower()
    for pre, c in (("mismatch", "warn"), ("approved", "good"), ("matched", "good"), ("rejected", "bad"), ("pending", "warn")):
        if k.startswith(pre):
            return mark_safe(f'<span class="pill {c}">{escape(t.replace("_", " "))}</span>')
    cls = "good" if k in GOOD else "warn" if k in WARN else "bad" if k in BAD else "info" if k in INFO else ""
    return mark_safe(f'<span class="pill {cls}">{escape(t.replace("_", " "))}</span>') if cls else escape(t)
