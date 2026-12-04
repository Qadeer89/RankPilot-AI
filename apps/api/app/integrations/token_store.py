"""Encrypted storage and refresh of Google OAuth tokens, shared by every
Google integration (Search Console, GA4, ...)
(RP-0501, SECURITY_SPECIFICATION.md #3: "Encrypt OAuth/connector tokens at
rest ... rotate/revoke on disconnect").
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import datetime, timezone

import httpx
from sqlalchemy.orm import Session

from app.core.encryption import decrypt_text, encrypt_text
from app.integrations.google_oauth_common import GoogleReauthRequired, TokenSet
from app.models.oauth_connection import OAuthConnection, OAuthConnectionStatus, OAuthProvider


def _serialize(token_set: TokenSet) -> str:
    return encrypt_text(
        json.dumps(
            {
                "access_token": token_set.access_token,
                "refresh_token": token_set.refresh_token,
                "token_type": token_set.token_type,
                "scope": token_set.scope,
            }
        )
    )


def _deserialize(encrypted: str) -> dict:
    return json.loads(decrypt_text(encrypted))


def upsert_connection(
    db: Session, organization_id: uuid.UUID, provider: OAuthProvider, token_set: TokenSet
) -> OAuthConnection:
    connection = (
        db.query(OAuthConnection)
        .filter(OAuthConnection.organization_id == organization_id, OAuthConnection.provider == provider)
        .one_or_none()
    )
    if connection is None:
        connection = OAuthConnection(
            organization_id=organization_id,
            provider=provider,
            encrypted_token_reference=_serialize(token_set),
            scopes=[token_set.scope],
            status=OAuthConnectionStatus.connected,
            expires_at=token_set.expires_at,
        )
        db.add(connection)
    else:
        # A refresh_token is only returned on the *first* consent grant;
        # keep the previously stored one if Google didn't send a new one.
        if token_set.refresh_token is None:
            existing = _deserialize(connection.encrypted_token_reference)
            token_set = TokenSet(
                access_token=token_set.access_token,
                refresh_token=existing.get("refresh_token"),
                expires_at=token_set.expires_at,
                scope=token_set.scope,
                token_type=token_set.token_type,
            )
        connection.encrypted_token_reference = _serialize(token_set)
        connection.scopes = [token_set.scope]
        connection.status = OAuthConnectionStatus.connected
        connection.expires_at = token_set.expires_at
    db.flush()
    return connection


PROVIDER_LABEL = {OAuthProvider.google_search_console: "Google Search Console", OAuthProvider.google_analytics: "Google Analytics"}


def _alert_reconnect_needed(db: Session, connection: OAuthConnection) -> None:
    """Tells the owner, once, at the moment a connection stops working (for example after the Google password was changed or access was revoked),
    instead of every scheduled sync failing silently. Never raises: an alert must not hide the original problem."""
    try:
        from app.models.organization import Organization
        from app.notifications.dispatch import notify_organization

        organization = db.get(Organization, connection.organization_id)
        if organization is None:
            return
        label = PROVIDER_LABEL.get(connection.provider, connection.provider.value)
        notify_organization(
            db, organization, website_id=None, event_type="integration_reconnect_needed", subject=f"{label} needs to be reconnected",
            message=f"RankPilot can no longer read {label} for your workspace (Google stopped accepting the saved login, for example after a password change). "
                    "Nothing is broken on your websites, but RankPilot's data from this source is going stale. Open Integrations and press Reconnect.",
        )
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).exception("Could not send the reconnect alert")


def connection_health(db: Session, organization_id: uuid.UUID) -> list[dict]:
    """What the dashboard banner shows: each Google connection this workspace has had and whether RankPilot can still use it."""
    rows = db.query(OAuthConnection).filter(OAuthConnection.organization_id == organization_id).all()
    return [
        {"provider": r.provider.value, "label": PROVIDER_LABEL.get(r.provider, r.provider.value), "status": r.status.value,
         "needs_reconnect": r.status == OAuthConnectionStatus.error}  # a disconnect the owner chose is not an alert
        for r in rows
    ]


def get_valid_access_token(
    db: Session,
    organization_id: uuid.UUID,
    provider: OAuthProvider,
    *,
    refresh_fn: Callable[[str], TokenSet],
) -> str:
    connection = (
        db.query(OAuthConnection)
        .filter(
            OAuthConnection.organization_id == organization_id,
            OAuthConnection.provider == provider,
            OAuthConnection.status == OAuthConnectionStatus.connected,
        )
        .one_or_none()
    )
    if connection is None:
        raise LookupError(f"No connected {provider.value} account for this organization.")

    stored = _deserialize(connection.encrypted_token_reference)

    if connection.expires_at and connection.expires_at > datetime.now(timezone.utc):
        return stored["access_token"]

    if not stored.get("refresh_token"):
        connection.status = OAuthConnectionStatus.error
        db.flush()
        _alert_reconnect_needed(db, connection)
        raise LookupError("Access token expired and no refresh token is available; reconnect required.")

    try:
        refreshed = refresh_fn(stored["refresh_token"])
    except GoogleReauthRequired:
        # Permanent: stop treating this connection as usable (so scheduled
        # syncs stop retrying a dead token and the account shows as needing
        # a reconnect) and commit that now, because callers roll back on the
        # exception that follows.
        connection.status = OAuthConnectionStatus.error
        db.commit()
        _alert_reconnect_needed(db, connection)
        raise
    connection.encrypted_token_reference = _serialize(refreshed)
    connection.expires_at = refreshed.expires_at
    db.flush()
    return refreshed.access_token


def disconnect(db: Session, organization_id: uuid.UUID, provider: OAuthProvider) -> None:
    connection = (
        db.query(OAuthConnection)
        .filter(OAuthConnection.organization_id == organization_id, OAuthConnection.provider == provider)
        .one_or_none()
    )
    if connection is None:
        return

    stored = _deserialize(connection.encrypted_token_reference)
    try:
        httpx.post(
            "https://oauth2.googleapis.com/revoke",
            data={"token": stored["access_token"]},
            timeout=10.0,
        )
    except httpx.HTTPError:
        pass  # Best-effort revoke; local status change below is what matters.

    connection.status = OAuthConnectionStatus.disconnected
    db.flush()
