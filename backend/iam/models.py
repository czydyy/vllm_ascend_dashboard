"""Persistent grants supplement, but never replace, users.role."""

from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String

from infrastructure.persistence.models import Base


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    sid = Column(String(36), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False, index=True)


class CustomRole(Base):
    __tablename__ = "iam_roles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String(48), unique=True, nullable=False)
    name = Column(String(64), nullable=False)
    description = Column(String(500), nullable=False, default="")
    # Permission definitions (including whether they may be delegated) live in the catalog.
    permissions = Column(JSON, nullable=False, default=list)
    version = Column(Integer, nullable=False, default=1)


class UserRole(Base):
    __tablename__ = "iam_user_roles"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role_id = Column(Integer, ForeignKey("iam_roles.id", ondelete="RESTRICT"), primary_key=True, index=True)
    expires_at = Column(DateTime, nullable=True)  # UTC; None is a permanent assignment.


class UserGrantVersion(Base):
    """Detect concurrent changes even if grants are changed back to the original set."""

    __tablename__ = "iam_user_grant_versions"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    revision = Column(Integer, default=1, nullable=False)


class AuthorizationAudit(Base):
    __tablename__ = "iam_authorization_audit"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # Audit history must survive deletion of the actor, target user or role.
    actor_id = Column(Integer, nullable=False, index=True)
    action = Column(String(64), nullable=False)
    target = Column(String(128), nullable=False, index=True)
    before = Column(JSON, nullable=False)
    after = Column(JSON, nullable=False)
    reason = Column(String(500), nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None), nullable=False)


class RetiredUsername(Base):
    """Prevent account reuse from inheriting historical name-based ownership."""

    __tablename__ = "iam_retired_usernames"
    username = Column(String(150), primary_key=True)


class ReportShare(Base):
    __tablename__ = "iam_report_shares"

    token_hash = Column(String(64), primary_key=True)
    target = Column(String(80), nullable=False, index=True)
    actor_id = Column(Integer, nullable=False)
    allow_download = Column(Boolean, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)


IAM_TABLES = (
    RetiredUsername.__table__,
    ReportShare.__table__,
    AuthSession.__table__,
    CustomRole.__table__,
    UserRole.__table__,
    UserGrantVersion.__table__,
    AuthorizationAudit.__table__,
)
