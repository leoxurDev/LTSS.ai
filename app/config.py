import os
from sqlalchemy.orm import Session
from app.database import SessionLocal
from app.models import AppSetting

DEFAULT_SETTINGS = {
    "gemini_api_key": "",
    "gemini_model": "gemini-2.0-flash",
    "gemini_fallback_model": "gemini-2.0-flash-lite",
    "smtp_host": "smtp.gmail.com",
    "smtp_port": "587",
    "smtp_user": "",
    "smtp_password": "",
    "smtp_from_email": "",
    "smtp_from_name": "LTSS Knowledge Base",
    "smtp_use_tls": "true",
    "base_url": "http://localhost:8000"
}

def get_setting(key: str, default: str = "") -> str:
    db = SessionLocal()
    try:
        setting = db.query(AppSetting).filter(AppSetting.key == key).first()
        if setting and setting.value is not None:
            return setting.value
        # Check environment variable
        env_val = os.getenv(key.upper())
        if env_val:
            return env_val
        return DEFAULT_SETTINGS.get(key, default)
    finally:
        db.close()

def set_setting(key: str, value: str, is_secret: bool = False):
    db = SessionLocal()
    try:
        setting = db.query(AppSetting).filter(AppSetting.key == key).first()
        if not setting:
            setting = AppSetting(key=key, value=value, is_secret=is_secret)
            db.add(setting)
        else:
            setting.value = value
            setting.is_secret = is_secret
        db.commit()
    finally:
        db.close()

def get_all_settings():
    db = SessionLocal()
    try:
        settings = {}
        for k, v in DEFAULT_SETTINGS.items():
            setting = db.query(AppSetting).filter(AppSetting.key == k).first()
            if setting and setting.value is not None:
                val = setting.value
            else:
                val = os.getenv(k.upper(), v)
            
            is_secret = k in ["gemini_api_key", "smtp_password"]
            settings[k] = {
                "value": val if not is_secret else (val[:4] + "••••••••" if val else ""),
                "has_value": bool(val),
                "is_secret": is_secret
            }
        return settings
    finally:
        db.close()
