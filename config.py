import os
from dotenv import load_dotenv

load_dotenv()

TELEGRAM_TOKEN: str = os.environ["TELEGRAM_TOKEN"]
FERNET_KEY: str = os.environ["FERNET_KEY"]

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///bot.db")
POLL_INTERVAL = int(os.getenv("POLL_INTERVAL", "60"))
IMAP_PORT = 993

KNOWN_IMAP_HOSTS: dict[str, str] = {
    # Yandex
    "yandex.ru": "imap.yandex.ru",
    "ya.ru": "imap.yandex.ru",
    "yandex.com": "imap.yandex.ru",
    "yandex.ua": "imap.yandex.ru",
    "yandex.kz": "imap.yandex.ru",
    "yandex.by": "imap.yandex.ru",
    # Yandex 360 (университеты и организации)
    "edu.hse.ru": "imap.yandex.ru",
    # Google
    "gmail.com": "imap.gmail.com",
    "googlemail.com": "imap.gmail.com",
    # Mail.ru Group
    "mail.ru": "imap.mail.ru",
    "inbox.ru": "imap.mail.ru",
    "list.ru": "imap.mail.ru",
    "bk.ru": "imap.mail.ru",
    # Microsoft
    "outlook.com": "imap-mail.outlook.com",
    "hotmail.com": "imap-mail.outlook.com",
    "live.com": "imap-mail.outlook.com",
}


def get_imap_host(email_addr: str) -> str | None:
    domain = email_addr.split("@")[-1].lower()
    return KNOWN_IMAP_HOSTS.get(domain)
