import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Literal


CredentialProvider = Literal[
    "alpaca", "massive", "alpha_vantage", "finnhub", "fred", "gdelt_cloud", "skewtape", "openai", "local_model",
]


@dataclass(frozen=True, repr=False)
class ApiCredential:
    key: str
    secret: str = ""


_EMPTY = ApiCredential("")


@contextmanager
def _credential_db(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA secure_delete = ON")
        db.execute("CREATE TABLE IF NOT EXISTS credential (provider TEXT PRIMARY KEY, key TEXT NOT NULL, secret TEXT NOT NULL)")
        yield db


class CredentialStore:
    def __init__(self, research_path: Path | None = None):
        self.path = research_path.with_name(f"{research_path.name}.credentials") if research_path is not None else None
        self._lock = Lock()
        self._values: dict[CredentialProvider, ApiCredential] = {}
        if self.path is not None and self.path.is_file():
            with _credential_db(self.path) as db:
                self._values = {provider: ApiCredential(key, secret) for provider, key, secret in db.execute("SELECT * FROM credential")}

    def get(self, provider: CredentialProvider) -> ApiCredential:
        with self._lock:
            return self._values.get(provider, _EMPTY)

    def configured(self) -> list[CredentialProvider]:
        with self._lock:
            return sorted(self._values)

    def set(self, provider: CredentialProvider, credential: ApiCredential | None) -> None:
        with self._lock:
            if self.path is not None:
                with _credential_db(self.path) as db:
                    if credential is None:
                        db.execute("DELETE FROM credential WHERE provider = ?", (provider,))
                    else:
                        db.execute("""
                            INSERT INTO credential VALUES (?, ?, ?)
                            ON CONFLICT(provider) DO UPDATE SET key = excluded.key, secret = excluded.secret
                        """, (provider, credential.key, credential.secret))
            if credential is None:
                self._values.pop(provider, None)
            else:
                self._values[provider] = credential
