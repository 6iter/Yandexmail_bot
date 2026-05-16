import asyncio
import imaplib
import email
import socket
import logging

from config import IMAP_PORT
from crypto import decrypt
from imap_utils import decode_mime, get_text_body, format_full_html, EmailFull, connect_imap

logger = logging.getLogger(__name__)

_running_workers: dict[int, asyncio.Task] = {}


async def start_worker(telegram_id: int, email_addr: str, encrypted_password: str,
                       imap_host: str, send_message) -> None:
    stop_worker(telegram_id)
    task = asyncio.create_task(
        _worker_loop(telegram_id, email_addr, encrypted_password, imap_host, send_message),
        name=f"worker-{telegram_id}",
    )
    _running_workers[telegram_id] = task
    logger.info("Started worker for telegram_id=%s", telegram_id)


async def _worker_loop(telegram_id: int, email_addr: str, encrypted_password: str,
                       imap_host: str, send_message) -> None:
    password = decrypt(encrypted_password)
    seen_uids: set[bytes] = set()

    while True:
        imap = None
        try:
            imap = await asyncio.to_thread(connect_imap, imap_host, email_addr, password)
            await asyncio.to_thread(imap.select, "INBOX")
            logger.info("Worker connected for %s", telegram_id)

            while True:
                new_messages = await asyncio.to_thread(_fetch_new, imap, seen_uids)
                for uid, msg in new_messages:
                    seen_uids.add(uid)
                    mail = EmailFull(
                        uid=uid.decode(),
                        from_=decode_mime(msg.get("From", "")),
                        subject=decode_mime(msg.get("Subject", "(без темы)")),
                        date=msg.get("Date", ""),
                        body=get_text_body(msg),
                    )
                    try:
                        await _send_long(send_message, telegram_id, format_full_html(mail))
                    except Exception as exc:
                        logger.warning("Failed to send to %s: %s", telegram_id, exc)

                # IDLE: blocks until server pushes a notification or 30s timeout
                await asyncio.to_thread(_idle_wait, imap, 30)

        except asyncio.CancelledError:
            logger.info("Worker cancelled for %s", telegram_id)
            return
        except Exception as exc:
            logger.warning("Worker error for %s: %s — reconnecting in 30s", telegram_id, exc)
            await asyncio.sleep(30)
        finally:
            if imap:
                try:
                    imap.logout()
                except Exception:
                    pass


def _idle_wait(imap: imaplib.IMAP4_SSL, timeout: int = 30) -> bool:
    """Send IMAP IDLE, block until server notifies new mail or timeout."""
    tag = imap._new_tag()
    imap.send(tag + b" IDLE\r\n")

    line = imap.readline()
    if not line.startswith(b"+"):
        # Server doesn't support IDLE — plain sleep fallback
        import time
        time.sleep(timeout)
        return False

    sock = imap.socket()
    sock.settimeout(timeout)
    new_mail = False

    try:
        while True:
            line = imap.readline()
            if b"EXISTS" in line or b"RECENT" in line:
                new_mail = True
                break
            if not line:
                break
    except (socket.timeout, TimeoutError, OSError):
        pass
    finally:
        sock.settimeout(None)
        try:
            imap.send(b"DONE\r\n")
            imap.readline()  # read the completion OK
        except Exception:
            pass

    return new_mail


def _fetch_new(imap: imaplib.IMAP4_SSL,
               seen_uids: set[bytes]) -> list[tuple[bytes, email.message.Message]]:
    imap.select("INBOX")
    status, data = imap.uid("search", None, "UNSEEN")
    if status != "OK" or not data[0]:
        return []

    results = []
    for uid in data[0].split():
        if uid in seen_uids:
            continue
        status, msg_data = imap.uid("fetch", uid, "(RFC822)")
        if status != "OK":
            continue
        results.append((uid, email.message_from_bytes(msg_data[0][1])))
    return results


async def _send_long(send_fn, chat_id: int, text: str) -> None:
    """Send text splitting into 4096-char chunks on newlines."""
    limit = 4096
    if len(text) <= limit:
        await send_fn(chat_id=chat_id, text=text, parse_mode="HTML")
        return

    chunks = []
    current = []
    current_len = 0
    for line in text.split("\n"):
        if current_len + len(line) + 1 > limit:
            chunks.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += len(line) + 1
    if current:
        chunks.append("\n".join(current))

    for chunk in chunks:
        await send_fn(chat_id=chat_id, text=chunk, parse_mode="HTML")


def stop_worker(telegram_id: int) -> None:
    task = _running_workers.pop(telegram_id, None)
    if task and not task.done():
        task.cancel()
        logger.info("Stopped worker for telegram_id=%s", telegram_id)


def get_active_workers() -> set[int]:
    return set(_running_workers.keys())
