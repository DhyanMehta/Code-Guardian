"""Authoritative source and atomic activation for installation standards."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import PurePosixPath
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from backend.db.models import Installation, StandardsRevision
from backend.rag.pinecone_store import MODEL, PineconeStandardsStore, StandardsSource, StandardsUnavailable


def _source(row: StandardsRevision) -> StandardsSource:
    return StandardsSource(row.installation_id, row.version, row.filename, row.markdown, row.embedding_model)


def _installation(db, installation_id: int):
    row = db.scalar(select(Installation).where(Installation.id == installation_id).with_for_update())
    if row is None or row.suspended_at or row.uninstalled_at:
        raise StandardsUnavailable("Standards installation is unavailable.")
    return row


class StandardsRepository:
    """Trusted callers resolve the authorized installation before staging or activating."""

    def __init__(self, sessions: sessionmaker):
        self._sessions = sessions

    def stage(self, installation_id: int, filename: str, markdown: str) -> StandardsSource:
        filename = unicodedata.normalize("NFC", filename)
        if (
            not filename.lower().endswith(".md") or len(filename) > 255
            or PurePosixPath(filename).name != filename or "\\" in filename
            or any(ord(char) < 32 for char in filename)
            or not markdown.strip() or len(markdown.encode("utf-8")) > 512 * 1024
        ):
            raise StandardsUnavailable("Invalid standards document.")
        version = hashlib.sha256(json.dumps(
            [installation_id, MODEL, filename, markdown], ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        source = StandardsSource(installation_id, version, filename, markdown)
        count = len(source.chunks())
        with self._sessions.begin() as db:
            _installation(db, installation_id)
            if db.get(StandardsRevision, version) is None:
                db.add(StandardsRevision(
                    installation_id=installation_id, version=version, filename=filename,
                    markdown=markdown, embedding_model=MODEL, chunk_count=count,
                ))
        return source

    def load_ready(self, installation_id: int, version: str) -> StandardsSource | None:
        with self._sessions() as db:
            row = db.scalar(select(StandardsRevision).join(Installation).where(
                StandardsRevision.version == version,
                StandardsRevision.installation_id == installation_id,
                StandardsRevision.indexed_at.is_not(None),
                Installation.suspended_at.is_(None),
                Installation.uninstalled_at.is_(None),
            ))
            return _source(row) if row is not None else None

    def active_version(self, installation_id: int) -> str | None:
        with self._sessions() as db:
            row = db.get(Installation, installation_id)
            if row is None or row.suspended_at or row.uninstalled_at:
                return None
            return row.pinecone_standards_version

    def _load_staged(self, installation_id: int, version: str) -> StandardsSource:
        with self._sessions() as db:
            installation = db.get(Installation, installation_id)
            if installation is None or installation.suspended_at or installation.uninstalled_at:
                raise StandardsUnavailable("Standards installation is unavailable.")
            row = db.get(StandardsRevision, version)
            if row is None or row.installation_id != installation_id:
                raise StandardsUnavailable("Standards revision is unavailable.")
            return _source(row)

    def activate(self, store: PineconeStandardsStore, installation_id: int, version: str,
                 *, expected_active: str | None) -> None:
        source = self._load_staged(installation_id, version)
        store.index(source)
        store.verify_indexed(source)
        with self._sessions.begin() as db:
            installation = _installation(db, installation_id)
            if installation.pinecone_standards_version not in (version, expected_active):
                raise StandardsUnavailable("Active standards changed before this revision was ready.")
            row = db.get(StandardsRevision, version)
            now = datetime.now(timezone.utc)
            row.indexed_at = row.indexed_at or now
            installation.pinecone_standards_version = version

    def reindex(self, store: PineconeStandardsStore, installation_id: int, version: str) -> None:
        source = self.load_ready(installation_id, version)
        if source is None:
            raise StandardsUnavailable("Only indexed standards revisions can be rebuilt.")
        store.index(source)
        store.verify_indexed(source)
