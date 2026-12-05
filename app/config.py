"""Settings bridge for LTSS.ai services (backed by Django SystemSetting / app_settings)."""

import os
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("LTSS_DB_PATH") or (BASE_DIR / "ltss_tool.db"))

DEFAULT_SETTINGS = {
    "gemini_api_key": "",
    "gemini_model": "gemini-flash-lite-latest",
    "gemini_fallback_model": "gemini-3-flash-preview",
    "smtp_host": "smtp.gmail.com",
    "smtp_port": "587",
    "smtp_user": "",
    "smtp_password": "",
    "smtp_from_email": "",
    "smtp_from_name": "LTSS Knowledge Base",
    "smtp_use_tls": "true",
    "base_url": "http://localhost:8000",
    "default_language": "en",
}


def _django_model():
    try:
        from django.apps import apps

        if apps.ready:
            return apps.get_model("core", "SystemSetting")
    except Exception:
        pass
    return None


def get_setting(key: str, default: str = "") -> str:
    Model = _django_model()
    if Model is not None:
        try:
            obj = Model.objects.filter(key=key).first()
            if obj and obj.value is not None and obj.value != "":
                return obj.value
        except Exception:
            pass
    else:
        try:
            if DB_PATH.exists():
                conn = sqlite3.connect(str(DB_PATH))
                row = conn.execute(
                    "SELECT value FROM app_settings WHERE key = ?", (key,)
                ).fetchone()
                conn.close()
                if row and row[0]:
                    return row[0]
        except Exception:
            pass

    env_val = os.getenv(key.upper())
    if env_val:
        return env_val
    return DEFAULT_SETTINGS.get(key, default)


def set_setting(key: str, value: str, is_secret: bool = False):
    Model = _django_model()
    if Model is not None:
        Model.objects.update_or_create(
            key=key, defaults={"value": value, "is_secret": is_secret}
        )
        return

    conn = sqlite3.connect(str(DB_PATH))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS app_settings (key VARCHAR(100) PRIMARY KEY, value TEXT, is_secret BOOLEAN)"
    )
    conn.execute(
        "INSERT INTO app_settings (key, value, is_secret) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, is_secret=excluded.is_secret",
        (key, value, int(bool(is_secret))),
    )
    conn.commit()
    conn.close()


def get_all_settings():
    settings = {}
    for k, default_val in DEFAULT_SETTINGS.items():
        val = get_setting(k, default_val)
        is_secret = k in ["gemini_api_key", "smtp_password"]
        settings[k] = {
            "value": val if not is_secret else (val[:4] + "••••••••" if val else ""),
            "has_value": bool(val),
            "is_secret": is_secret,
        }
    return settings
