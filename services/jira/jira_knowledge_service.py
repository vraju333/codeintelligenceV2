from __future__ import annotations

import hashlib
import json
import threading
from sqlalchemy import create_engine
from services.retrieval.vector_store import (PgVectorStore, VectorDocument, StaleIndexError)

from langchain_huggingface import HuggingFaceEmbeddings
from sqlalchemy.orm import Session

from db_models import JiraKnowledge
from config import settings
from services.scanner.java_scanner_service import JavaScannerService


class JiraKnowledgeService:
    """Local JIRA knowledge base: DB is source of truth, pgvector is rebuilt from DB."""

    def __init__(self):
        self.embeddings = HuggingFaceEmbeddings(
            model_name="sentence-transformers/all-MiniLM-L6-v2"
        )
        self._lock = threading.RLock()
        self._snapshots = {}
        self._pg_engine = None

    def save_and_index(
        self,
        db: Session,
        jira_id: str,
        requirement: str,
        title: str | None = None,
    ) -> dict:
        jira_id = (jira_id or "").strip().upper()
        requirement = (requirement or "").strip()
        title = (title or "").strip() or None

        if not jira_id:
            raise ValueError("JIRA ID is required")
        if len(requirement) < 3:
            raise ValueError("Requirement is required")

        try:
            project_path = JavaScannerService().scan().project_path
        except Exception:
            project_path = None

        row = db.query(JiraKnowledge).filter(JiraKnowledge.jira_id == jira_id).first()
        if row:
            row.title = title
            row.requirement = requirement
            row.project_path = project_path
            action = "updated"
        else:
            row = JiraKnowledge(
                jira_id=jira_id,
                title=title,
                requirement=requirement,
                project_path=project_path,
            )
            db.add(row)
            action = "created"

        db.commit()
        db.refresh(row)
        index_info = self.rebuild_index(db)

        return {
            "status": "SAVED_AND_INDEXED",
            "action": action,
            "jira": self._to_dict(row),
            "index": index_info,
        }

    def list_all(self, db: Session) -> list[dict]:
        rows = db.query(JiraKnowledge).order_by(JiraKnowledge.updated_at.desc()).all()
        return [self._to_dict(row) for row in rows]

    def rebuild_index(self, db: Session) -> dict:
        rows = db.query(JiraKnowledge).order_by(JiraKnowledge.id).all()
        with self._lock:
            scope = self._scope()
            revision, docs = self._documents(rows, scope)
            self._sync(scope, revision, docs)
            return {"documents": len(docs), "status": "INDEXED", "provider": "pgvector"}

    def search(self, db: Session, query: str, top_k: int = 5, project_path: str | None = None) -> list[dict]:
        query = (query or "").strip()
        if not query:
            return []

        return self._search_pg(db, query, top_k, project_path)

    @staticmethod
    def _normalize_scope(value):
        return str(value or "").strip().replace("\\", "/").rstrip("/").lower()

    @staticmethod
    def _scope(project_path=None):
        scope = JiraKnowledgeService._normalize_scope(
            settings.JAVA_PROJECT_PATH if project_path is None else project_path)
        if not scope:
            raise ValueError("Select a project before using JIRA vector retrieval")
        return scope

    def _documents(self, rows, scope):
        docs = []
        for row in rows:
            if self._normalize_scope(row.project_path) != scope:
                continue
            content = "\n".join(filter(None, [f"JIRA: {row.jira_id}",
                f"Title: {row.title}" if row.title else None,
                f"Requirement: {row.requirement}",
                f"Project: {row.project_path}" if row.project_path else None]))
            docs.append((str(row.id), content, self._to_dict(row)))
        revision = hashlib.sha256(json.dumps(["all-MiniLM-L6-v2", docs], sort_keys=True).encode()).hexdigest()
        return revision, docs

    def _primary(self, scope):
        if self._pg_engine is None:
            url = settings.POSTGRES_DATABASE_URL
            if not url or not url.startswith("postgresql"):
                raise ValueError("PostgreSQL URL required for JIRA pgvector")
            self._pg_engine = create_engine(url, pool_pre_ping=True)
        return PgVectorStore(self._pg_engine, "jira_knowledge", scope)

    def _sync(self, scope, revision, docs):
        primary = self._primary(scope)
        vectors = self.embeddings.embed_documents([d[1] for d in docs]) if docs else []
        records = [VectorDocument(d[0], d[1], d[2], v) for d, v in zip(docs, vectors)]
        if len(records) != len(docs):
            raise RuntimeError("Incomplete embedding batch")
        primary.ensure_schema()
        primary.replace(records, revision)
        self._snapshots[scope] = revision
        return primary

    def _search_pg(self, db, query, top_k, project_path=None):
        with self._lock:
            scope = self._scope(project_path)
            rows = db.query(JiraKnowledge).order_by(JiraKnowledge.id).all()
            revision, docs = self._documents(rows, scope)
            snapshot = self._snapshots.get(scope)
            if snapshot is None or snapshot != revision:
                primary = self._sync(scope, revision, docs)
            else:
                primary = self._primary(scope)
            embedding = self.embeddings.embed_query(query)
            try:
                hits = primary.search(embedding, top_k, revision)
            except StaleIndexError:
                primary = self._sync(scope, revision, docs)
                hits = primary.search(embedding, top_k, revision)
            current = {str(row.id): row for row in rows if self._normalize_scope(row.project_path) == scope}
            return [{**self._to_dict(current[hit.id]), "similarity_score": hit.score,
                     "matched_by": "JIRA_RAG", "vector_provider": "pgvector"}
                    for hit in hits if hit.id in current]

    @staticmethod
    def _to_dict(row: JiraKnowledge) -> dict:
        return {
            "id": row.id,
            "jira_id": row.jira_id,
            "title": row.title,
            "requirement": row.requirement,
            "project_path": row.project_path,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }


jira_knowledge_service = JiraKnowledgeService()
