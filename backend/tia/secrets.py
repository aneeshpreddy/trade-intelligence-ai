"""Credentials in the macOS Keychain (through `keyring`), never in files, settings or logs.

Items live under the service name "Trade Intelligence AI". Tests swap in `MemoryStore` so they never touch
the real Keychain.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Protocol

log = logging.getLogger(__name__)

SERVICE = "Trade Intelligence AI"


class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...
    def set(self, name: str, value: str) -> None: ...
    def delete(self, name: str) -> None: ...


class KeychainStore:
    def get(self, name: str) -> str | None:
        import keyring

        try:
            return keyring.get_password(SERVICE, name)
        except Exception as e:  # locked keychain, no backend: treat as missing, never log the value
            log.warning("could not read %s from the Keychain: %s", name, type(e).__name__)
            return None

    def set(self, name: str, value: str) -> None:
        import keyring

        keyring.set_password(SERVICE, name, value)

    def delete(self, name: str) -> None:
        import keyring
        from keyring.errors import PasswordDeleteError

        with contextlib.suppress(PasswordDeleteError):
            keyring.delete_password(SERVICE, name)


class MemoryStore:
    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.items.get(name)

    def set(self, name: str, value: str) -> None:
        self.items[name] = value

    def delete(self, name: str) -> None:
        self.items.pop(name, None)


_store: SecretStore = KeychainStore()


def store() -> SecretStore:
    return _store


def set_store(s: SecretStore) -> None:
    global _store
    _store = s
