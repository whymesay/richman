import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import uuid4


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
        db.execute("CREATE TABLE IF NOT EXISTS integrations (id INTEGER PRIMARY KEY, revision TEXT NOT NULL, data TEXT NOT NULL)")
        yield db


class CredentialStore:
    def __init__(self, research_path: Path | None = None):
        self.path = research_path.with_name(f"{research_path.name}.credentials") if research_path is not None else None
        self._lock = Lock()
        self._values: dict[CredentialProvider, ApiCredential] = {}
        self._integrations: tuple[str, dict[str, str]] = ("0", {})
        if self.path is not None and self.path.is_file():
            with _credential_db(self.path) as db:
                self._values = {provider: ApiCredential(key, secret) for provider, key, secret in db.execute("SELECT * FROM credential")}
                self._integrations = self._read_integrations(db)

    @staticmethod
    def _read_integrations(db: sqlite3.Connection) -> tuple[str, dict[str, str]]:
        row = db.execute("SELECT revision, data FROM integrations WHERE id = 1").fetchone()
        return (row[0], json.loads(row[1])) if row else ("0", {})

    def integrations(self) -> tuple[str, dict[str, str]]:
        with self._lock:
            revision, values = self._integrations
            return revision, values.copy()

    def save_integrations(self, previous: str, values: dict[str, str]) -> str | None:
        """Commit an entire edit, including write-only URLs, under one revision."""
        with self._lock:
            revision = uuid4().hex
            if self.path is not None:
                with _credential_db(self.path) as db:
                    db.execute("BEGIN IMMEDIATE")
                    self._integrations = self._read_integrations(db)
                    if previous != self._integrations[0]:
                        return None
                    db.execute("INSERT OR REPLACE INTO integrations VALUES (1, ?, ?)", (revision, json.dumps(values)))
            elif previous != self._integrations[0]:
                return None
            self._integrations = revision, values.copy()
            return revision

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
