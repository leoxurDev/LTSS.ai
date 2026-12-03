import sqlite3
from django.conf import settings
from django.core.management.base import BaseCommand
from core.models import SystemSetting


class Command(BaseCommand):
    help = "Imports legacy app_settings into Django SystemSetting and removes legacy demo user rows."

    def handle(self, *args, **options):
        db_path = settings.DATABASES["default"]["NAME"]
        conn = sqlite3.connect(str(db_path))
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

        imported = 0
        if "app_settings" in tables:
            rows = conn.execute(
                "SELECT key, value, is_secret FROM app_settings"
            ).fetchall()
            for key, value, is_secret in rows:
                if value is not None:
                    _, created = SystemSetting.objects.get_or_create(
                        key=key,
                        defaults={"value": value, "is_secret": bool(is_secret)},
                    )
                    if created:
                        imported += 1

        # Remove old hardcoded demo user accounts from legacy table if present
        if "users" in tables:
            conn.execute(
                "DELETE FROM users WHERE username IN ('admin', 'lead', 'sre', 'sme', 'viewer')"
            )
            conn.commit()

        conn.close()
        self.stdout.write(
            self.style.SUCCESS(
                f"Legacy sync complete (imported {imported} settings, scrubbed demo user table)."
            )
        )
