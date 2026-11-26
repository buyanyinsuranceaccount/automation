from collections.abc import Generator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


_engine: Engine | None = None
SessionLocal: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine, SessionLocal
    if _engine is None:
        settings = get_settings()
        connect_args = {}
        if settings.sqlite_url.startswith("sqlite"):
            connect_args["check_same_thread"] = False
        _engine = create_engine(settings.sqlite_url, connect_args=connect_args)
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=_engine)
    return _engine


def reset_engine() -> None:
    """Reset the cached engine (used by tests when DATA_DIR changes)."""
    global _engine, SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    SessionLocal = None


def _sqlite_expand_document_category_check(conn) -> None:
    """Allow new 'mulkiya' category on existing SQLite documents tables."""
    from sqlalchemy import text

    row = conn.execute(
        text(
            "SELECT sql FROM sqlite_master "
            "WHERE type='table' AND name='documents'"
        )
    ).fetchone()
    if not row or not row[0]:
        return
    table_sql = row[0]
    if "'mulkiya'" in table_sql or '"mulkiya"' in table_sql:
        return
    if "mulkiya_front" not in table_sql:
        return
    # Rebuild without CHECK so legacy + new category values coexist.
    conn.execute(text("PRAGMA foreign_keys=OFF"))
    conn.execute(
        text(
            """
            CREATE TABLE documents_new (
                id VARCHAR(36) NOT NULL,
                job_id VARCHAR(36) NOT NULL,
                category VARCHAR(32) NOT NULL,
                original_filename VARCHAR(255) NOT NULL,
                stored_filename VARCHAR(255) NOT NULL,
                relative_path VARCHAR(512) NOT NULL,
                content_type VARCHAR(128) NOT NULL,
                size_bytes INTEGER NOT NULL,
                content_sha256 VARCHAR(64),
                created_at DATETIME NOT NULL,
                PRIMARY KEY (id),
                FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE
            )
            """
        )
    )
    cols = {
        r[1] for r in conn.execute(text("PRAGMA table_info(documents)")).fetchall()
    }
    select_sha = "content_sha256" if "content_sha256" in cols else "NULL"
    conn.execute(
        text(
            f"""
            INSERT INTO documents_new (
                id, job_id, category, original_filename, stored_filename,
                relative_path, content_type, size_bytes, content_sha256, created_at
            )
            SELECT
                id, job_id, category, original_filename, stored_filename,
                relative_path, content_type, size_bytes, {select_sha}, created_at
            FROM documents
            """
        )
    )
    conn.execute(text("DROP TABLE documents"))
    conn.execute(text("ALTER TABLE documents_new RENAME TO documents"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_documents_job_id ON documents (job_id)"))
    conn.execute(text("PRAGMA foreign_keys=ON"))


def init_db() -> None:
    from app import models  # noqa: F401
    from sqlalchemy import text

    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    # Lightweight SQLite column adds for existing local MVP databases
    with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            extraction_cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(job_extractions)")).fetchall()
            }
            if extraction_cols and "needs_refresh" not in extraction_cols:
                conn.execute(
                    text(
                        "ALTER TABLE job_extractions "
                        "ADD COLUMN needs_refresh BOOLEAN NOT NULL DEFAULT 0"
                    )
                )
            document_cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(documents)")).fetchall()
            }
            if document_cols and "content_sha256" not in document_cols:
                conn.execute(
                    text("ALTER TABLE documents ADD COLUMN content_sha256 VARCHAR(64)")
                )
            job_cols = {
                row[1] for row in conn.execute(text("PRAGMA table_info(jobs)")).fetchall()
            }
            if job_cols and "insurance_type" not in job_cols:
                # Existing jobs are Renewal jobs.
                conn.execute(
                    text(
                        "ALTER TABLE jobs "
                        "ADD COLUMN insurance_type VARCHAR(32) NOT NULL DEFAULT 'renewal'"
                    )
                )
            _sqlite_expand_document_category_check(conn)


def get_db() -> Generator[Session, None, None]:
    get_engine()
    assert SessionLocal is not None
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
