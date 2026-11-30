"""Explicit, append-only SQLite publishing epochs, including same-content rollback."""

import argparse
import hashlib
import json
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from app.persistence.database import get_connection
from app.rag.retrieval import RunbookRetriever


def current_publication(connection: sqlite3.Connection) -> dict | None:
    row = connection.execute('SELECT version,corpus_sha256 FROM knowledge_releases ORDER BY version DESC LIMIT 1').fetchone()
    return dict(row) if row else None


def publish_knowledge(database_path: Path, *, operator: str, retriever: RunbookRetriever | None = None) -> dict:
    if not operator.strip() or len(operator) > 100:
        raise ValueError('A bounded local publisher label is required')
    source = retriever if retriever is not None else RunbookRetriever.from_directory()
    # Capture the actual validated snapshot before acquiring the write lock.
    if any(hashlib.sha256(c.text.encode('utf-8')).hexdigest() != c.content_sha256 for c in source.chunks):
        raise ValueError('Runbook content hash is inconsistent')
    if RunbookRetriever(source.chunks).corpus_sha256 != source.corpus_sha256:
        raise ValueError('Runbook corpus hash is inconsistent')
    chunks = json.dumps([asdict(c) for c in source.chunks],ensure_ascii=False)
    with get_connection(database_path) as connection:
        connection.execute('BEGIN IMMEDIATE')
        cursor = connection.execute(
            'INSERT INTO knowledge_releases(corpus_sha256,chunks_json,published_by,created_at) VALUES (?,?,?,?)',
            (source.corpus_sha256,chunks,operator,datetime.now(UTC).isoformat()))
        version = cursor.lastrowid
    return {'version':version,'corpus_sha256':source.corpus_sha256,'published_by':operator}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,required=True)
    parser.add_argument('--operator',required=True)
    args = parser.parse_args()
    if not args.database.is_file(): parser.exit(2,'Database must exist and be upgraded separately after backup.\n')
    try:
        result = publish_knowledge(args.database,operator=args.operator)
    except (OSError,ValueError,sqlite3.DatabaseError):
        parser.exit(2,'Knowledge publication failed; check schema and runbook validity. No action executed.\n')
    print(json.dumps(result,ensure_ascii=False))


if __name__ == '__main__': main()
