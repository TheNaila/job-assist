"""Phone- and laptop-friendly web agent for saving jobs to OneDrive."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
import os
from pathlib import Path
import threading
from typing import Optional
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .job_description import (
    JobDescriptionError,
    build_job_description,
    make_filename,
)
from .onedrive import AuthenticationRequired, DeviceFlow, OneDriveClient, OneDriveError


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_FOLDER = "Job Applications"


@dataclass
class PendingAuth:
    flow: DeviceFlow
    status: str = "waiting"
    error: Optional[str] = None


class JobAssistServer(ThreadingHTTPServer):
    """HTTP server carrying app configuration and auth state."""

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        *,
        client: Optional[OneDriveClient],
        onedrive_folder: str,
    ) -> None:
        super().__init__(server_address, handler_class)
        self.client = client
        self.onedrive_folder = onedrive_folder
        self.pending_auth: Optional[PendingAuth] = None
        self.auth_lock = threading.Lock()


class JobAssistHandler(BaseHTTPRequestHandler):
    server: JobAssistServer

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            self._home()
        elif path == "/connect":
            self._connect()
        elif path == "/health":
            self._json({"ok": True})
        else:
            self._not_found()

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/save":
            self._save()
        else:
            self._not_found()

    def log_message(self, format: str, *args: object) -> None:
        # Keep terminal logs concise while still recording useful requests.
        print(f"{self.address_string()} - {format % args}")

    def _home(self, *, message: str = "", error: str = "") -> None:
        connected = self.server.client.is_connected() if self.server.client else False
        auth_state = self._auth_state_html(connected)
        message_html = _notice(message, "success") if message else ""
        error_html = _notice(error, "error") if error else ""
        self._html(
            "Job Assist",
            f"""
            <section class="card">
              <h1>Job Assist</h1>
              <p>Save a job description to OneDrive from your phone or laptop.</p>
              {auth_state}
            </section>
            {message_html}
            {error_html}
            <section class="card">
              <form method="post" action="/save">
                <label for="url">Job posting URL</label>
                <input id="url" name="url" type="url"
                  placeholder="https://company.example/jobs/software-engineer">

                <label for="description">Optional pasted description or notes</label>
                <textarea id="description" name="description" rows="12"
                  placeholder="Paste the description here if the job board blocks downloads."></textarea>

                <button type="submit">Save to OneDrive</button>
              </form>
            </section>
            """,
        )

    def _connect(self) -> None:
        if not self.server.client:
            self._home(
                error=(
                    "Set JOB_ASSIST_MS_CLIENT_ID to your Microsoft app client ID, "
                    "then restart the agent."
                )
            )
            return
        if self.server.client.is_connected():
            self._home(message="OneDrive is already connected.")
            return

        with self.server.auth_lock:
            pending = self.server.pending_auth
            if not pending or pending.status in {"done", "error"}:
                try:
                    flow = self.server.client.start_device_flow()
                except OneDriveError as exc:
                    self._home(error=str(exc))
                    return
                pending = PendingAuth(flow=flow)
                self.server.pending_auth = pending
                thread = threading.Thread(
                    target=_complete_auth,
                    args=(self.server, pending),
                    daemon=True,
                )
                thread.start()

        self._html(
            "Connect OneDrive",
            f"""
            <section class="card">
              <h1>Connect OneDrive</h1>
              <p>Open this Microsoft page on any device and enter the code:</p>
              <p><a class="button-link" href="{escape(pending.flow.verification_uri)}"
                target="_blank" rel="noreferrer">Open Microsoft device login</a></p>
              <div class="code">{escape(pending.flow.user_code)}</div>
              <p>{escape(pending.flow.message)}</p>
              <p class="muted">This page can be refreshed after you finish signing in.</p>
              <p><a href="/">Back to Job Assist</a></p>
            </section>
            """,
        )

    def _save(self) -> None:
        if not self.server.client:
            self._home(
                error=(
                    "Set JOB_ASSIST_MS_CLIENT_ID to your Microsoft app client ID, "
                    "then restart the agent."
                )
            )
            return
        if not self.server.client.is_connected():
            self._home(error="Connect OneDrive before saving a job.")
            return

        try:
            fields = self._read_form()
            url = fields.get("url", "")
            pasted_text = fields.get("description", "")
            description = build_job_description(url=url, pasted_text=pasted_text)
            filename = make_filename(description)
            web_url = self.server.client.upload_text(
                folder=self.server.onedrive_folder,
                filename=filename,
                text=description.to_markdown(),
            )
        except (AuthenticationRequired, JobDescriptionError, OneDriveError) as exc:
            self._home(error=str(exc))
            return

        link = f" <a href=\"{escape(web_url)}\">Open in OneDrive</a>" if web_url else ""
        self._home(message=f"Saved {escape(filename)} to OneDrive.{link}")

    def _auth_state_html(self, connected: bool) -> str:
        if not self.server.client:
            return _notice("OneDrive is not configured yet.", "error")
        if connected:
            return _notice("OneDrive connected.", "success")

        pending = self.server.pending_auth
        if pending and pending.status == "error":
            return _notice(f"OneDrive connection failed: {pending.error}", "error")
        if pending and pending.status == "waiting":
            return _notice(
                "Waiting for Microsoft sign-in to finish. Refresh after signing in.",
                "info",
            )
        return '<p><a class="button-link" href="/connect">Connect OneDrive</a></p>'

    def _read_form(self) -> dict[str, str]:
        length = int(self.headers.get("Content-Length", "0"))
        if length > 2_000_000:
            raise JobDescriptionError("The submitted job description is too large.")
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        parsed = parse_qs(raw, keep_blank_values=True)
        return {key: values[0].strip() for key, values in parsed.items()}

    def _html(self, title: str, body: str, status: int = 200) -> None:
        content = _page(title, body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _json(self, payload: dict[str, object]) -> None:
        content = (str(payload).replace("'", '"')).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _not_found(self) -> None:
        self._html("Not found", "<h1>Not found</h1>", status=404)


def run() -> None:
    """Start the web agent."""

    host = os.getenv("JOB_ASSIST_HOST", DEFAULT_HOST)
    port = int(os.getenv("JOB_ASSIST_PORT", str(DEFAULT_PORT)))
    client_id = os.getenv("JOB_ASSIST_MS_CLIENT_ID", "").strip()
    tenant = os.getenv("JOB_ASSIST_MS_TENANT", "common").strip() or "common"
    token_path = Path(
        os.getenv("JOB_ASSIST_TOKEN_PATH", str(Path.home() / ".job_assist" / "token.json"))
    )
    folder = os.getenv("JOB_ASSIST_ONEDRIVE_FOLDER", DEFAULT_FOLDER)
    client = (
        OneDriveClient(client_id=client_id, tenant=tenant, token_path=token_path)
        if client_id
        else None
    )
    server = JobAssistServer(
        (host, port),
        JobAssistHandler,
        client=client,
        onedrive_folder=folder,
    )
    print(f"Job Assist running at http://{host}:{port}")
    if host in {"0.0.0.0", "::"}:
        print("Open this address from your phone using this machine's network name or IP.")
    server.serve_forever()


def _complete_auth(server: JobAssistServer, pending: PendingAuth) -> None:
    try:
        assert server.client is not None
        server.client.complete_device_flow(pending.flow)
        pending.status = "done"
    except OneDriveError as exc:
        pending.status = "error"
        pending.error = str(exc)


def _notice(message: str, kind: str) -> str:
    return f'<div class="notice {kind}">{message}</div>'


def _page(title: str, body: str) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)}</title>
  <style>
    :root {{
      color-scheme: light dark;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      line-height: 1.5;
    }}
    body {{
      margin: 0 auto;
      max-width: 760px;
      padding: 1rem;
      background: Canvas;
      color: CanvasText;
    }}
    .card {{
      border: 1px solid color-mix(in srgb, CanvasText 15%, transparent);
      border-radius: 16px;
      margin: 1rem 0;
      padding: 1rem;
      box-shadow: 0 1px 8px color-mix(in srgb, CanvasText 8%, transparent);
    }}
    label {{
      display: block;
      font-weight: 700;
      margin-top: 1rem;
    }}
    input, textarea, button {{
      border: 1px solid color-mix(in srgb, CanvasText 25%, transparent);
      border-radius: 10px;
      box-sizing: border-box;
      display: block;
      font: inherit;
      margin-top: 0.35rem;
      padding: 0.75rem;
      width: 100%;
    }}
    button, .button-link {{
      background: #2563eb;
      border: 0;
      border-radius: 10px;
      color: white;
      cursor: pointer;
      display: inline-block;
      font-weight: 700;
      margin-top: 1rem;
      padding: 0.75rem 1rem;
      text-decoration: none;
      width: auto;
    }}
    .notice {{
      border-radius: 12px;
      margin: 1rem 0;
      padding: 0.75rem 1rem;
    }}
    .success {{ background: #dcfce7; color: #166534; }}
    .error {{ background: #fee2e2; color: #991b1b; }}
    .info {{ background: #dbeafe; color: #1e40af; }}
    .code {{
      border: 1px dashed currentColor;
      border-radius: 12px;
      font-size: 2rem;
      font-weight: 800;
      letter-spacing: 0.08em;
      padding: 1rem;
      text-align: center;
    }}
    .muted {{ opacity: 0.75; }}
    footer {{ font-size: 0.85rem; margin: 2rem 0; opacity: 0.7; }}
  </style>
</head>
<body>
  {body}
  <footer>Job Assist agent - {now}</footer>
</body>
</html>"""


if __name__ == "__main__":
    run()
