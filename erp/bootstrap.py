"""First-start setup for serverless hosting (Vercel), where you cannot run manage.py by hand.

On the first request after a cold start this makes sure that
  1. all database migrations are applied,
  2. an admin user exists (from DJANGO_SUPERUSER_USERNAME / DJANGO_SUPERUSER_PASSWORD), and
  3. roles and starter master data exist (demo users only if SEED_DEMO_PASSWORD is set).
Every step is idempotent, so running it again changes nothing. Enabled by default on Vercel; control with AUTO_SETUP=0/1.
"""
import logging
import os
import threading

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

log = logging.getLogger(__name__)
_lock = threading.Lock()
_done = False


def setup():
    from django.contrib.auth import get_user_model
    from erp.models import Item

    connection.ensure_connection()
    executor = MigrationExecutor(connection)
    if executor.migration_plan(executor.loader.graph.leaf_nodes()):
        log.warning("Applying database migrations")
        call_command("migrate", interactive=False, verbosity=0)

    User = get_user_model()
    name, pwd = os.environ.get("DJANGO_SUPERUSER_USERNAME"), os.environ.get("DJANGO_SUPERUSER_PASSWORD")
    if name and pwd and not User.objects.filter(is_superuser=True).exists():
        User.objects.create_superuser(name, os.environ.get("DJANGO_SUPERUSER_EMAIL", ""), pwd)
        log.warning("Created admin user %s", name)

    if not Item.objects.exists():
        call_command("seed_demo", password=os.environ.get("SEED_DEMO_PASSWORD") or None, verbosity=0)


def run_once():
    global _done
    if _done:
        return
    with _lock:
        if _done:
            return
        try:
            setup()
            _done = True
        except Exception:  # keep the site up; retry on the next request
            log.exception("Automatic setup failed")


class AutoSetupMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        run_once()
        return self.get_response(request)


class ConfigGuardMiddleware:
    """If required production settings are missing, say exactly what to set instead of failing obscurely."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.conf import settings
        from django.http import HttpResponse
        errors = getattr(settings, "CONFIG_ERRORS", [])
        if errors:
            items = "".join(f"<li>{e}</li>" for e in errors)
            return HttpResponse(
                "<!DOCTYPE html><html><body style='font-family:system-ui;max-width:640px;margin:60px auto'>"
                "<h2>Taheri ERP: configuration incomplete</h2><p>The application is deployed but cannot start yet. Set these "
                "environment variables in the hosting dashboard (Project Settings, Environment Variables, enable Production), then redeploy:</p>"
                f"<ul>{items}</ul><p>Also set DJANGO_SUPERUSER_USERNAME and DJANGO_SUPERUSER_PASSWORD to create your first admin login.</p>"
                "</body></html>", status=503)
        return self.get_response(request)
