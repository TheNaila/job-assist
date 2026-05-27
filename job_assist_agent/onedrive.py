"""Microsoft Graph OneDrive integration for Job Assist."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import time
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
DEFAULT_SCOPE = "offline_access User.Read Files.ReadWrite"


class OneDriveError(RuntimeError):
    """Raised when OneDrive authentication or upload fails."""


class AuthenticationRequired(OneDriveError):
    """Raised when a token is needed before uploading."""


@dataclass(frozen=True)
class DeviceFlow:
    """Microsoft OAuth device-code flow details."""

    device_code: str
    user_code: str
    verification_uri: str
    expires_at: datetime
    interval: int
    message: str


class OneDriveClient:
    """Small Microsoft Graph client using OAuth device-code auth."""

    def __init__(
        self,
        *,
        client_id: str,
        tenant: str = "common",
        token_path: Optional[Path] = None,
        scope: str = DEFAULT_SCOPE,
    ) -> None:
        if not client_id:
            raise ValueError("client_id is required")
        self.client_id = client_id
        self.tenant = tenant or "common"
        self.scope = scope
        self.token_path = token_path or Path.home() / ".job_assist" / "token.json"

    @property
    def token_endpoint(self) -> str:
        return (
            f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/token"
        )

    @property
    def device_code_endpoint(self) -> str:
        return (
            f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/devicecode"
        )

    def is_connected(self) -> bool:
        token = self._load_token()
        return bool(token and token.get("refresh_token"))

    def start_device_flow(self) -> DeviceFlow:
        payload = self._post_form(
            self.device_code_endpoint,
            {"client_id": self.client_id, "scope": self.scope},
        )
        expires_in = int(payload.get("expires_in", 900))
        return DeviceFlow(
            device_code=payload["device_code"],
            user_code=payload["user_code"],
            verification_uri=payload.get(
                "verification_uri",
                payload.get("verification_url", "https://microsoft.com/devicelogin"),
            ),
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
            interval=int(payload.get("interval", 5)),
            message=payload.get("message", "Sign in to Microsoft to continue."),
        )

    def complete_device_flow(
        self, flow: DeviceFlow, *, stop_at: Optional[datetime] = None
    ) -> dict[str, Any]:
        """Poll Microsoft until the user authorizes the device code."""

        stop_at = stop_at or flow.expires_at
        interval = max(flow.interval, 1)
        while datetime.now(timezone.utc) < stop_at:
            try:
                token = self._post_form(
                    self.token_endpoint,
                    {
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                        "client_id": self.client_id,
                        "device_code": flow.device_code,
                    },
                )
            except OneDriveError as exc:
                error = _extract_oauth_error(exc)
                if error == "authorization_pending":
                    time.sleep(interval)
                    continue
                if error == "slow_down":
                    interval += 5
                    time.sleep(interval)
                    continue
                if error == "expired_token":
                    raise AuthenticationRequired(
                        "The Microsoft device code expired. Start OneDrive connection again."
                    ) from exc
                raise
            token = self._stamp_token(token)
            self._save_token(token)
            return token
        raise AuthenticationRequired(
            "Timed out waiting for Microsoft sign-in to complete."
        )

    def upload_text(self, *, folder: str, filename: str, text: str) -> str:
        """Upload text to OneDrive and return the file's web URL."""

        access_token = self._access_token()
        folder = folder.strip("/ ")
        one_drive_path = f"{folder}/{filename}" if folder else filename
        quoted_path = quote(one_drive_path, safe="/")
        url = f"{GRAPH_ROOT}/me/drive/root:/{quoted_path}:/content"
        request = Request(
            url,
            data=text.encode("utf-8"),
            method="PUT",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "text/markdown; charset=utf-8",
            },
        )
        try:
            with urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise OneDriveError(_read_error(exc)) from exc
        except URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise OneDriveError(f"OneDrive upload failed: {reason}") from exc
        return payload.get("webUrl", "")

    def _access_token(self) -> str:
        token = self._load_token()
        if not token:
            raise AuthenticationRequired("Connect OneDrive before saving jobs.")

        expires_at = float(token.get("expires_at", 0))
        if expires_at > time.time() + 60 and token.get("access_token"):
            return str(token["access_token"])

        refresh_token = token.get("refresh_token")
        if not refresh_token:
            raise AuthenticationRequired("Connect OneDrive before saving jobs.")

        refreshed = self._post_form(
            self.token_endpoint,
            {
                "grant_type": "refresh_token",
                "client_id": self.client_id,
                "refresh_token": refresh_token,
                "scope": self.scope,
            },
        )
        refreshed = self._stamp_token(refreshed)
        if "refresh_token" not in refreshed:
            refreshed["refresh_token"] = refresh_token
        self._save_token(refreshed)
        return str(refreshed["access_token"])

    def _load_token(self) -> Optional[dict[str, Any]]:
        if not self.token_path.exists():
            return None
        try:
            return json.loads(self.token_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def _save_token(self, token: dict[str, Any]) -> None:
        self.token_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary_path = self.token_path.with_suffix(".tmp")
        temporary_path.write_text(json.dumps(token, indent=2), encoding="utf-8")
        os.chmod(temporary_path, 0o600)
        temporary_path.replace(self.token_path)

    @staticmethod
    def _stamp_token(token: dict[str, Any]) -> dict[str, Any]:
        expires_in = int(token.get("expires_in", 3600))
        token["expires_at"] = time.time() + expires_in
        return token

    @staticmethod
    def _post_form(url: str, values: dict[str, str]) -> dict[str, Any]:
        data = urlencode(values).encode("utf-8")
        request = Request(
            url,
            data=data,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise OneDriveError(_read_error(exc)) from exc
        except URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise OneDriveError(f"Microsoft Graph request failed: {reason}") from exc


def _read_error(exc: HTTPError) -> str:
    try:
        payload = json.loads(exc.read().decode("utf-8"))
    except (OSError, json.JSONDecodeError):
        return f"Microsoft Graph request failed: HTTP {exc.code}"
    error_code = payload.get("error")
    message = payload.get("error_description")
    if not message and isinstance(payload.get("error"), dict):
        error_code = payload["error"].get("code", error_code)
        message = payload["error"].get("message")
    if not message:
        message = f"HTTP {exc.code}"
    if error_code:
        return f"{error_code}: {message}"
    return str(message)


def _extract_oauth_error(exc: OneDriveError) -> str:
    text = str(exc)
    if text.startswith("{"):
        try:
            payload = json.loads(text)
            return str(payload.get("error", ""))
        except json.JSONDecodeError:
            return ""
    for error in ("authorization_pending", "slow_down", "expired_token"):
        if error in text:
            return error
    return ""
