"""Private Telegram Bot API client with secret redaction and ambiguous-delivery safety."""

from __future__ import annotations

from dataclasses import dataclass
import html
import requests

from isro_radar.http_client import redact_secrets
from isro_radar.models import AlertEvent


DELIVERY_CONFIRMED_SENT = "confirmed_sent"
DELIVERY_CONFIRMED_FAILED = "confirmed_failed"
DELIVERY_AMBIGUOUS = "ambiguous"


@dataclass
class DeliveryResult:
    status: str  # confirmed_sent | confirmed_failed | ambiguous
    message_id: int | None = None
    error: str | None = None
    retry_after_s: int | None = None


def format_alert_message(event: AlertEvent, *, is_test: bool = False) -> str:
    """Format a concise private Telegram HTML message matching the build-guide template."""
    header_parts = [event.headline]
    if event.centre_display:
        header_parts.append(event.centre_display)
    if event.ad_number:
        header_parts.append(event.ad_number)
    header = " / ".join(header_parts)
    if is_test and not header.startswith("TEST"):
        header = f"TEST • {header}"

    lines = [f"<b>{html.escape(header)}</b>"]
    if event.role_line:
        lines.append(html.escape(event.role_line))
    for line in event.change_lines:
        if line:
            lines.append(html.escape(line))
    for line in event.fit_lines:
        if line:
            lines.append(html.escape(line))

    links: list[str] = []
    if event.notice_url:
        links.append(f'<a href="{html.escape(event.notice_url, quote=True)}">Open official notice</a>')
    if event.apply_url:
        links.append(f'<a href="{html.escape(event.apply_url, quote=True)}">Apply on the official portal</a>')
    if links:
        lines.append(" • ".join(links))
    return "\n".join(lines)


class TelegramClient:
    """Sends private Bot API alerts without ever leaking tokens or blindly retrying ambiguous sends."""

    def __init__(
        self,
        token: str,
        chat_id: str,
        *,
        connect_timeout_s: float = 10.0,
        read_timeout_s: float = 20.0,
        session: requests.Session | None = None,
    ) -> None:
        self._token = token.strip()
        self._chat_id = str(chat_id).strip()
        self.connect_timeout_s = connect_timeout_s
        self.read_timeout_s = read_timeout_s
        self.session = session or requests.Session()

    def send_event(self, event: AlertEvent, *, is_test: bool = False) -> DeliveryResult:
        if not self._token or not self._chat_id:
            return DeliveryResult(
                status=DELIVERY_CONFIRMED_FAILED,
                error="Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID",
            )
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": format_alert_message(event, is_test=is_test),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            resp = self.session.post(
                url,
                json=payload,
                timeout=(self.connect_timeout_s, self.read_timeout_s),
            )
        except requests.ConnectTimeout as exc:
            # Connection never opened -> request was definitely not delivered
            return DeliveryResult(
                status=DELIVERY_CONFIRMED_FAILED,
                error=f"ConnectTimeout: {redact_secrets(str(exc), (self._token,))}",
            )
        except (requests.ReadTimeout, requests.exceptions.ChunkedEncodingError) as exc:
            # Request may have reached Telegram -> DO NOT blindly resend!
            return DeliveryResult(
                status=DELIVERY_AMBIGUOUS,
                error=f"Ambiguous delivery ({type(exc).__name__}): {redact_secrets(str(exc), (self._token,))}",
            )
        except requests.ConnectionError as exc:
            msg = redact_secrets(str(exc), (self._token,))
            # Distinguish connection reset mid-response (ambiguous) vs DNS/refused before send (confirmed failure)
            if any(k in msg.lower() for k in ("reset", "aborted", "broken pipe", "remote disconnected", "eof")):
                return DeliveryResult(status=DELIVERY_AMBIGUOUS, error=f"Ambiguous connection drop: {msg}")
            return DeliveryResult(status=DELIVERY_CONFIRMED_FAILED, error=f"ConnectionError: {msg}")
        except requests.RequestException as exc:
            return DeliveryResult(
                status=DELIVERY_AMBIGUOUS,
                error=f"Ambiguous request error ({type(exc).__name__}): {redact_secrets(str(exc), (self._token,))}",
            )

        if resp.status_code == 429:
            retry_after = None
            try:
                retry_after = int(resp.json().get("parameters", {}).get("retry_after", 60))
            except Exception:
                retry_after = 60
            return DeliveryResult(
                status=DELIVERY_CONFIRMED_FAILED,
                error="Telegram HTTP 429 rate limited",
                retry_after_s=retry_after,
            )

        if resp.status_code != 200:
            desc = ""
            try:
                desc = redact_secrets(str(resp.json().get("description", "")), (self._token,))
            except Exception:
                desc = ""
            return DeliveryResult(
                status=DELIVERY_CONFIRMED_FAILED,
                error=f"Telegram HTTP {resp.status_code}" + (f": {desc}" if desc else ""),
            )

        try:
            data = resp.json()
        except Exception:
            return DeliveryResult(
                status=DELIVERY_AMBIGUOUS,
                error="Telegram returned HTTP 200 with unparseable JSON body",
            )

        if isinstance(data, dict) and data.get("ok") is True:
            msg_id = None
            result = data.get("result")
            if isinstance(result, dict) and isinstance(result.get("message_id"), int):
                msg_id = result["message_id"]
            return DeliveryResult(status=DELIVERY_CONFIRMED_SENT, message_id=msg_id)

        desc = redact_secrets(str(data.get("description", "unknown error")), (self._token,)) if isinstance(data, dict) else "unexpected body"
        return DeliveryResult(status=DELIVERY_CONFIRMED_FAILED, error=f"Telegram ok=false: {desc}")
