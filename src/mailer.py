"""Outgoing mail: password resets and address confirmations.

Plain SMTP, so any provider works (Brevo, Resend, Mailgun, a mailbox's own
server). Configured by the environment, never by `config.yml`, since it holds
a secret:

- `SMTP_HOST`, `SMTP_PORT` (587 by default);
- `SMTP_USERNAME`, `SMTP_PASSWORD` (both empty: no authentication);
- `SMTP_FROM`, the sender, e.g. `Tamis Jobs <no-reply@example.com>`;
- `SMTP_SECURITY`: `starttls` (default), `ssl` (port 465) or `none`.

Without `SMTP_HOST` and `SMTP_FROM` the mailer is not configured: the pages
fall back on Telegram, or on the administrator. A sending failure raises
`MailError` without the password or the message in it, for the logs.
"""
import asyncio
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

logger = logging.getLogger(__name__)

SECURITY = ("starttls", "ssl", "none")
_TIMEOUT_S = 20


class MailError(RuntimeError):
    pass


class Mailer:
    def __init__(self, host: str = "", port: int = 587, username: str = "",
                 password: str = "", sender: str = "", security: str = "starttls"):
        self.host = host.strip()
        self.port = int(port)
        self.username = username
        self.password = password
        self.sender = sender.strip()
        self.security = security if security in SECURITY else "starttls"

    @classmethod
    def from_env(cls, env=None) -> "Mailer":
        env = os.environ if env is None else env
        security = (env.get("SMTP_SECURITY") or "starttls").strip().lower()
        default_port = 465 if security == "ssl" else 587
        try:
            port = int(env.get("SMTP_PORT") or default_port)
        except ValueError:
            port = default_port
        return cls(host=env.get("SMTP_HOST") or "", port=port,
                   username=env.get("SMTP_USERNAME") or "",
                   password=env.get("SMTP_PASSWORD") or "",
                   sender=env.get("SMTP_FROM") or "", security=security)

    @property
    def configured(self) -> bool:
        return bool(self.host and parseaddr(self.sender)[1])

    def describe(self) -> str:
        """For the startup log: where mail goes out, never the secret."""
        if not self.configured:
            return "outgoing mail: not configured (SMTP_HOST / SMTP_FROM)"
        return (f"outgoing mail: {self.host}:{self.port} ({self.security}) "
                f"as {parseaddr(self.sender)[1]}")

    def message(self, to: str, subject: str, text: str) -> EmailMessage:
        msg = EmailMessage()
        name, address = parseaddr(self.sender)
        msg["From"] = formataddr((name, address)) if name else address
        msg["To"] = to
        msg["Subject"] = subject
        msg["Message-ID"] = make_msgid(domain=address.rsplit("@", 1)[-1])
        # Transactional: no auto-replies, no tracking.
        msg["Auto-Submitted"] = "auto-generated"
        msg.set_content(text)
        return msg

    def _send_sync(self, msg: EmailMessage) -> None:
        context = ssl.create_default_context()
        try:
            if self.security == "ssl":
                client: smtplib.SMTP = smtplib.SMTP_SSL(
                    self.host, self.port, timeout=_TIMEOUT_S, context=context)
            else:
                client = smtplib.SMTP(self.host, self.port, timeout=_TIMEOUT_S)
            with client:
                if self.security == "starttls":
                    client.starttls(context=context)
                if self.username or self.password:
                    client.login(self.username, self.password)
                client.send_message(msg)
        except (OSError, smtplib.SMTPException) as e:
            raise MailError(f"{type(e).__name__} from {self.host}:{self.port}") from None

    async def send(self, to: str, subject: str, text: str) -> None:
        if not self.configured:
            raise MailError("outgoing mail is not configured")
        await asyncio.to_thread(self._send_sync, self.message(to, subject, text))
