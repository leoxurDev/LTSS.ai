import datetime
from sqlalchemy import Column, Integer, String, Text, Float, Boolean, DateTime, ForeignKey
from sqlalchemy.orm import relationship
from app.database import Base

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(100), unique=True, index=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    full_name = Column(String(150), default="Administrator")
    email = Column(String(150), nullable=True)
    role = Column(String(50), default="admin")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class Application(Base):
    __tablename__ = "applications"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), index=True, nullable=False)
    description = Column(Text, nullable=True)
    domain = Column(String(100), default="General Enterprise")
    sme_default_email = Column(String(150), nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

    sessions = relationship("SessionModel", back_populates="application", cascade="all, delete-orphan")
    documents = relationship("Document", back_populates="application", cascade="all, delete-orphan")
    approval_requests = relationship("ApprovalRequest", back_populates="application", cascade="all, delete-orphan")

class SessionModel(Base):
    __tablename__ = "sessions"

    id = Column(Integer, primary_key=True, index=True)
    application_id = Column(Integer, ForeignKey("applications.id"), nullable=False)
    name = Column(String(250), nullable=False)
    duration = Column(String(50), default="Auto-detect")
    sme_name = Column(String(150), nullable=True)
    sme_email = Column(String(150), nullable=True)
    source_type = Column(String(50), default="manual_upload") # manual_upload, gdrive, sharepoint, url
    source_url = Column(Text, nullable=True)
    file_path = Column(Text, nullable=True)
    file_name = Column(String(250), nullable=True)
    file_size = Column(Integer, default=0)
    status = Column(String(50), default="draft") # draft, uploaded, processing, transcribed, completed, pending_approval, approved, changes_requested, error
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

    application = relationship("Application", back_populates="sessions")
    transcript_segments = relationship("TranscriptSegment", back_populates="session", cascade="all, delete-orphan", order_by="TranscriptSegment.timestamp_seconds")
    documents = relationship("Document", back_populates="session", cascade="all, delete-orphan")
    approval_requests = relationship("ApprovalRequest", back_populates="session", cascade="all, delete-orphan")

class TranscriptSegment(Base):
    __tablename__ = "transcript_segments"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=False)
    timestamp_seconds = Column(Float, default=0.0)
    timestamp_formatted = Column(String(20), default="00:00")
    speaker = Column(String(100), default="Speaker")
    text = Column(Text, nullable=False)
    visual_summary = Column(Text, nullable=True)
    image_path = Column(Text, nullable=True) # URL or path to thumbnail/frame
    order_idx = Column(Integer, default=0)

    session = relationship("SessionModel", back_populates="transcript_segments")

class Document(Base):
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=True)
    application_id = Column(Integer, ForeignKey("applications.id"), nullable=True)
    doc_type = Column(String(50), nullable=False) # 'SUD', 'SOP', 'TRANSCRIPT'
    title = Column(String(250), nullable=False)
    content = Column(Text, nullable=False)
    version = Column(Integer, default=1)
    status = Column(String(50), default="draft") # draft, pending_approval, approved, changes_requested
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

    session = relationship("SessionModel", back_populates="documents")
    application = relationship("Application", back_populates="documents")
    revisions = relationship("Revision", back_populates="document", cascade="all, delete-orphan", order_by="Revision.version.desc()")
    approval_requests = relationship("ApprovalRequest", back_populates="document", cascade="all, delete-orphan")

class Revision(Base):
    __tablename__ = "revisions"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, ForeignKey("documents.id"), nullable=False)
    version = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    author = Column(String(100), default="System")
    change_summary = Column(Text, nullable=True)
    diff_content = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    document = relationship("Document", back_populates="revisions")

class ApprovalRequest(Base):
    __tablename__ = "approval_requests"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, ForeignKey("documents.id"), nullable=False)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=True)
    application_id = Column(Integer, ForeignKey("applications.id"), nullable=True)
    token = Column(String(100), unique=True, index=True, nullable=False)
    sme_email = Column(String(150), nullable=False)
    sme_name = Column(String(150), nullable=True)
    status = Column(String(50), default="pending") # pending, approved, changes_requested
    comments = Column(Text, nullable=True)
    requested_by = Column(String(100), default="System")
    requested_at = Column(DateTime, default=datetime.datetime.utcnow)
    responded_at = Column(DateTime, nullable=True)

    document = relationship("Document", back_populates="approval_requests")
    session = relationship("SessionModel", back_populates="approval_requests")
    application = relationship("Application", back_populates="approval_requests")

class AppSetting(Base):
    __tablename__ = "app_settings"

    key = Column(String(100), primary_key=True)
    value = Column(Text, nullable=True)
    is_secret = Column(Boolean, default=False)
