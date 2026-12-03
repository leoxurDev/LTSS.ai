import hashlib
import os
import secrets
from typing import Optional
from sqlalchemy.orm import Session
from app.models import User

# In-memory session store: token -> user_dict
ACTIVE_SESSIONS = {}

def hash_password(password: str, salt: Optional[str] = None) -> str:
    if not salt:
        salt = secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac(
        'sha256',
        password.encode('utf-8'),
        salt.encode('utf-8'),
        100000
    )
    return f"{salt}${key.hex()}"

def verify_password(password: str, password_hash: str) -> bool:
    try:
        salt, key_hex = password_hash.split('$', 1)
        test_key = hashlib.pbkdf2_hmac(
            'sha256',
            password.encode('utf-8'),
            salt.encode('utf-8'),
            100000
        )
        return secrets.compare_digest(test_key.hex(), key_hex)
    except Exception:
        return False

def init_default_user(db: Session):
    admin = db.query(User).filter(User.username == "admin").first()
    if not admin:
        admin = User(
            username="admin",
            password_hash=hash_password("admin123"),
            full_name="System Administrator",
            email="admin@example.com",
            role="admin"
        )
        db.add(admin)
        db.commit()

def authenticate_user(db: Session, username: str, password: str) -> Optional[User]:
    user = db.query(User).filter(User.username == username).first()
    if not user:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user

def create_user_session(user: User) -> str:
    token = secrets.token_urlsafe(32)
    ACTIVE_SESSIONS[token] = {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role
    }
    return token

def get_current_user_from_token(token: Optional[str]) -> Optional[dict]:
    if not token:
        return None
    return ACTIVE_SESSIONS.get(token)

def destroy_user_session(token: Optional[str]):
    if token and token in ACTIVE_SESSIONS:
        del ACTIVE_SESSIONS[token]
