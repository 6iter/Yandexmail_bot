from cryptography.fernet import Fernet
from config import FERNET_KEY

_fernet = Fernet(FERNET_KEY.encode())


def encrypt(plaintext: str) -> str:
    return _fernet.encrypt(plaintext.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet.decrypt(token.encode()).decode()


def generate_key() -> str:
    """Run once to generate a key to put in .env"""
    return Fernet.generate_key().decode()
