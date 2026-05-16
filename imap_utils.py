import imaplib
import email
import html
import re
from email.header import decode_header
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from dataclasses import dataclass
from datetime import datetime, timezone

from config import IMAP_PORT


class _HTMLTextExtractor(HTMLParser):
    _SKIP_TAGS = {"script", "style", "head"}

    def __init__(self):
        super().__init__()
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP_TAGS:
            self._skip += 1
        if tag in ("br", "p", "tr", "div", "li"):
            self._parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP_TAGS:
            self._skip = max(0, self._skip - 1)

    def handle_data(self, data):
        if not self._skip:
            self._parts.append(data)

    def get_text(self) -> str:
        text = "".join(self._parts)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def html_to_text(html_str: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(html_str)
    return parser.get_text()


@dataclass
class EmailSummary:
    uid: str
    from_: str
    from_name: str
    subject: str
    date: str
    date_dt: datetime | None
    seen: bool


@dataclass
class EmailFull:
    uid: str
    from_: str
    subject: str
    date: str
    body: str


def decode_mime(s: str | None) -> str:
    if not s:
        return ""
    parts = decode_header(s)
    result = []
    for part, enc in parts:
        if isinstance(part, bytes):
            result.append(part.decode(enc or "utf-8", errors="replace"))
        else:
            result.append(part)
    return "".join(result).strip()


def get_text_body(msg: email.message.Message) -> str:
    plain = None
    html_body = None

    if msg.is_multipart():
        for part in msg.walk():
            if part.get("Content-Disposition"):
                continue
            ct = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ct == "text/plain" and plain is None:
                plain = decoded
            elif ct == "text/html" and html_body is None:
                html_body = decoded
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                html_body = decoded
            else:
                plain = decoded

    if plain:
        return plain
    if html_body:
        return html_to_text(html_body)
    return ""


def _parse_date(date_str: str) -> datetime | None:
    try:
        return parsedate_to_datetime(date_str)
    except Exception:
        return None


def format_date(dt: datetime | None, raw: str) -> str:
    if not dt:
        return raw
    try:
        now = datetime.now(timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        delta = now - dt_utc

        time_str = dt_utc.strftime("%H:%M")
        if delta.days == 0:
            return f"Сегодня {time_str}"
        elif delta.days == 1:
            return f"Вчера {time_str}"
        elif delta.days < 7:
            days = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
            return f"{days[dt_utc.weekday()]} {time_str}"
        else:
            months = ["янв", "фев", "мар", "апр", "май", "июн",
                      "июл", "авг", "сен", "окт", "ноя", "дек"]
            return f"{dt_utc.day} {months[dt_utc.month - 1]}"
    except Exception:
        return raw


def _extract_name(from_raw: str) -> str:
    """Extract display name from 'Name <email>' or return email."""
    if "<" in from_raw:
        name = from_raw.split("<")[0].strip().strip('"')
        return name if name else from_raw.split("<")[1].rstrip(">")
    return from_raw


def connect_imap(imap_host: str, email_addr: str, password: str) -> imaplib.IMAP4_SSL:
    imap = imaplib.IMAP4_SSL(imap_host, IMAP_PORT)
    imap.login(email_addr, password)
    return imap


def _parse_summary(imap: imaplib.IMAP4_SSL, uid: bytes) -> EmailSummary | None:
    status, data = imap.uid(
        "fetch", uid,
        "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"
    )
    if status != "OK" or not data or not data[0]:
        return None

    raw_flags = data[0][0].decode() if isinstance(data[0][0], bytes) else str(data[0][0])
    seen = "\\Seen" in raw_flags

    msg = email.message_from_bytes(data[0][1])
    from_raw = decode_mime(msg.get("From", ""))
    date_raw = msg.get("Date", "")
    date_dt = _parse_date(date_raw)

    return EmailSummary(
        uid=uid.decode(),
        from_=from_raw,
        from_name=_extract_name(from_raw),
        subject=decode_mime(msg.get("Subject", "(без темы)")),
        date=format_date(date_dt, date_raw),
        date_dt=date_dt,
        seen=seen,
    )


def fetch_recent(imap_host: str, email_addr: str, password: str, count: int = 20) -> list[EmailSummary]:
    imap = connect_imap(imap_host, email_addr, password)
    try:
        imap.select("INBOX")
        status, data = imap.uid("search", None, "ALL")
        if status != "OK" or not data[0]:
            return []

        uids = list(reversed(data[0].split()[-count:]))
        return [s for uid in uids if (s := _parse_summary(imap, uid))]
    finally:
        imap.logout()


def fetch_unread(imap_host: str, email_addr: str, password: str) -> list[EmailSummary]:
    imap = connect_imap(imap_host, email_addr, password)
    try:
        imap.select("INBOX")
        status, data = imap.uid("search", None, "UNSEEN")
        if status != "OK" or not data[0]:
            return []

        uids = list(reversed(data[0].split()))
        return [s for uid in uids if (s := _parse_summary(imap, uid))]
    finally:
        imap.logout()


def count_unread(imap_host: str, email_addr: str, password: str) -> int:
    imap = connect_imap(imap_host, email_addr, password)
    try:
        imap.select("INBOX")
        status, data = imap.uid("search", None, "UNSEEN")
        if status != "OK" or not data[0]:
            return 0
        return len(data[0].split())
    finally:
        imap.logout()


def fetch_by_uid(imap_host: str, email_addr: str, password: str, uid: str) -> EmailFull | None:
    imap = connect_imap(imap_host, email_addr, password)
    try:
        imap.select("INBOX")
        status, data = imap.uid("fetch", uid.encode(), "(RFC822)")
        if status != "OK" or not data or not data[0]:
            return None

        msg = email.message_from_bytes(data[0][1])

        # Mark as read
        imap.uid("store", uid.encode(), "+FLAGS", "\\Seen")

        date_raw = msg.get("Date", "")
        date_dt = _parse_date(date_raw)

        return EmailFull(
            uid=uid,
            from_=decode_mime(msg.get("From", "")),
            subject=decode_mime(msg.get("Subject", "(без темы)")),
            date=format_date(date_dt, date_raw),
            body=get_text_body(msg)[:3500],
        )
    finally:
        imap.logout()


def search_emails(imap_host: str, email_addr: str, password: str, query: str) -> list[EmailSummary]:
    imap = connect_imap(imap_host, email_addr, password)
    try:
        imap.select("INBOX")
        try:
            # Try UTF-8 search (works on Yandex, Mail.ru)
            status, data = imap.uid("search", "CHARSET", "UTF-8",
                                    "OR", f'SUBJECT "{query}"', f'FROM "{query}"')
        except Exception:
            try:
                status, data = imap.uid("search", None, f'TEXT "{query}"')
            except Exception:
                return []

        if status != "OK" or not data[0]:
            return []

        uids = list(reversed(data[0].split()[-30:]))
        return [s for uid in uids if (s := _parse_summary(imap, uid))]
    finally:
        imap.logout()


def format_summary_html(em: EmailSummary, index: int) -> str:
    icon = "📩" if not em.seen else "📨"
    subject = html.escape(em.subject[:55])
    sender = html.escape(em.from_name[:35])
    date = html.escape(em.date)
    return f"{icon} <b>{subject}</b>\n    👤 {sender}  🕐 {date}"


def format_full_html(mail: EmailFull) -> str:
    return (
        f"📧 <b>{html.escape(mail.subject)}</b>\n\n"
        f"👤 <b>От:</b> {html.escape(mail.from_)}\n"
        f"🕐 <b>Дата:</b> {html.escape(mail.date)}\n"
        f"{'─' * 20}\n\n"
        f"{html.escape(mail.body)}"
    )
