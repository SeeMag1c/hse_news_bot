import os

from cryptography.fernet import Fernet, InvalidToken

from app.ai.contracts import AIError


class KeyCipher:
    """Authenticated encryption; master key stays outside PostgreSQL."""

    def __init__(self, master_key: bytes | None = None):
        key = master_key or os.environ.get("AI_MASTER_KEY", "").encode()
        try:
            self.cipher = Fernet(key)
        except (ValueError, TypeError):
            raise AIError("encryption_key_missing_or_invalid") from None

    def encrypt(self, secret: str) -> str:
        return self.cipher.encrypt(secret.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self.cipher.decrypt(ciphertext.encode()).decode()
        except (InvalidToken, ValueError):
            raise AIError("credential_decryption_failed") from None
