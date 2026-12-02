from __future__ import annotations

import hashlib
import os
import threading
from sqlalchemy import create_engine
from services.retrieval.vector_store import (PgVectorStore, FaissVectorStore, VectorDocument, FallbackVectorSearch, StaleIndexError)
import json
import re
from pathlib import Path
from typing import Any

from langchain_core.documents import Document
from langchain_community.vectorstores import FAISS
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy.orm import Session

from config import settings
from db_models import KnowledgeDocument
from services.knowledge.common_entity_extractor import CommonKnowledgeEntityExtractor


class KnowledgeIngestionService:
    """Ingest engineering documents into DB + semantic RAG + Neo4j relationships."""

    ALLOWED_TYPES = {"ARCHITECTURE", "API", "RELEASE", "TEST", "TEST_REPORT", "REQUIREMENT", "JIRA", "CODE_CHANGE", "MAPPING"}

    def __init__(self):
        self.embeddings = HuggingFaceEmbeddings(
            model_name="sentence-transformers/all-MiniLM-L6-v2"
        )
        self.splitter = RecursiveCharacterTextSplitter(
            chunk_size=900, chunk_overlap=120
        )
        self.index_root = Path("knowledge_rag_indexes")
        self._vectors: dict[str, FAISS] = {}
        self.entity_extractor = CommonKnowledgeEntityExtractor()
        self._pg_engine = None
        self._snapshots = {}
        self._lock = threading.RLock()

    def _project_path(self) -> str:
        value = (
            getattr(settings, "PYTHON_PROJECT_PATH", None)
            or getattr(settings, "JAVA_PROJECT_PATH", None)
            or "ACTIVE_PROJECT"
        )
        try:
            return str(Path(str(value)).expanduser().resolve())
        except Exception:
            return str(value)

    def ingest(
        self,
        db: Session,
        *,
        source_type: str,
        title: str,
        content: str,
        source_ref: str | None = None,
        metadata: dict[str, Any] | None = None,
        project_path: str | None = None,
    ) -> dict:
        source_type = str(source_type or "").strip().upper()
        title = str(title or "").strip()
        content = str(content or "").strip()
        if source_type not in self.ALLOWED_TYPES:
            raise ValueError("source_type must be one of: " + ", ".join(sorted(self.ALLOWED_TYPES)))
        if not title:
            raise ValueError("title is required")
        if not content:
            raise ValueError("content is required")

        project_path = project_path or self._project_path()
        extracted = self.entity_extractor.extract(content, source_type)
        combined_metadata = dict(metadata or {})
        combined_metadata["extracted"] = extracted

        if source_ref:
            existing = (db.query(KnowledgeDocument)
                        .filter_by(project_path=project_path, source_type=source_type,
                                   source_ref=source_ref, content=content, status="ACTIVE")
                        .order_by(KnowledgeDocument.id.desc()).first())
            if existing is not None:
                # Preserve distinct metadata/version lineage rather than overwriting it.
                if self._decode_entities(existing.metadata_json) == combined_metadata:
                    return {"status": "INGESTED", "document": self._row(existing),
                            "extracted": extracted, "rag": self.rebuild_rag(db, project_path),
                            "neo4j": self._sync_document_to_neo4j(existing, extracted), "reused": True}

        row = KnowledgeDocument(
            source_type=source_type,
            title=title,
            content=content,
            project_path=project_path,
            source_ref=(source_ref or None),
            metadata_json=json.dumps(combined_metadata, ensure_ascii=False),
            status="ACTIVE",
        )
        db.add(row)
        db.commit()
        db.refresh(row)

        rag = self.rebuild_rag(db, project_path)
        graph = self._sync_document_to_neo4j(row, extracted)
        return {
            "status": "INGESTED",
            "document": self._row(row),
            "extracted": extracted,
            "rag": rag,
            "neo4j": graph,
        }

    def list_documents(self, db: Session) -> dict:
        project_path = self._project_path()
        rows = (
            db.query(KnowledgeDocument)
            .filter(KnowledgeDocument.project_path == project_path)
            .filter(KnowledgeDocument.status == "ACTIVE")
            .order_by(KnowledgeDocument.id.desc())
            .all()
        )
        return {"project_path": project_path, "documents": [self._row(x) for x in rows]}

    def rebuild_rag(self, db: Session, project_path: str | None = None) -> dict:
        project_path = project_path or self._project_path()
        rows = (
            db.query(KnowledgeDocument)
            .filter(KnowledgeDocument.project_path == project_path)
            .filter(KnowledgeDocument.status == "ACTIVE")
            .all()
        )
        # Refresh extraction only on explicit rebuild, not on search.
        docs: list[Document] = []
        # Rebuild is also the migration path when extraction rules improve.
        # Re-extract canonical entities from the stored source text, persist the
        # refreshed metadata, and re-sync Neo4j before rebuilding FAISS.
        for row in rows:
            extracted = self.entity_extractor.extract(row.content, row.source_type)
            try:
                metadata = json.loads(row.metadata_json or "{}")
            except Exception:
                metadata = {}
            metadata["extracted"] = extracted
            row.metadata_json = json.dumps(metadata, ensure_ascii=False)
            self._sync_document_to_neo4j(row, extracted)

        # Persist refreshed extraction metadata as one transaction.
        db.commit()

        docs = self._chunks(rows)
        if self._use_pgvector():
            with self._lock:
                revision = self._revision(docs)
                self._sync_vectors(project_path, revision, docs)
            return {"status": "INDEXED" if docs else "EMPTY", "documents": len(rows), "chunks": len(docs), "vector_provider": "pgvector"}

        key = self._project_key(project_path)
        folder = self.index_root / key
        if not docs:
            self._vectors.pop(project_path, None)
            for name in ("index.faiss", "index.pkl"):
                (folder / name).unlink(missing_ok=True)
            return {"status": "EMPTY", "documents": 0, "chunks": 0}

        vector = FAISS.from_documents(docs, self.embeddings)
        self._vectors[project_path] = vector
        folder.mkdir(parents=True, exist_ok=True)
        vector.save_local(str(folder))
        return {"status": "INDEXED", "documents": len(rows), "chunks": len(docs)}

    def search(self, db: Session, query: str, top_k: int = 5, project_path: str | None = None) -> dict:
        query = str(query or "").strip()
        if not query:
            raise ValueError("query is required")
        project_path = project_path or self._project_path()
        if self._use_pgvector():
            return self._search_pg(db, query, top_k, project_path)
        vector = self._vectors.get(project_path)
        if vector is None:
            vector = self._load_vector(project_path)
        if vector is None:
            self.rebuild_rag(db, project_path)
            vector = self._vectors.get(project_path)
        if vector is None:
            return {"query": query, "results": [], "total_matches": 0, "vector_provider": "faiss"}

        pairs = vector.similarity_search_with_score(query, k=max(1, min(int(top_k), 10)))
        result = self._format_results(query, project_path, pairs)
        result["vector_provider"] = "faiss"
        return result

    def _format_results(self, query, project_path, pairs):
        results = []
        for doc, distance in pairs:
            if str(doc.metadata.get("project_path") or "").casefold() != project_path.casefold():
                continue
            results.append({
                "knowledge_document_id": doc.metadata.get("knowledge_document_id"),
                "chunk_id": doc.metadata.get("chunk_id"),
                "chunk_index": doc.metadata.get("chunk_index", doc.metadata.get("chunk")),
                "total_chunks": doc.metadata.get("total_chunks"),
                "title": doc.metadata.get("title"),
                "source_type": doc.metadata.get("source_type"),
                "source_ref": doc.metadata.get("source_ref"),
                "project_path": doc.metadata.get("project_path"),
                "entities": self._decode_entities(doc.metadata.get("entities_json")),
                "text": doc.page_content,
                "distance": float(distance),
            })
        return {"query": query, "results": results, "total_matches": len(results)}

    @staticmethod
    def _use_pgvector():
        return os.getenv("CI_KNOWLEDGE_VECTOR_PROVIDER", "pgvector").lower() == "pgvector"

    def _chunks(self, rows):
        docs = []
        seen = set()
        for row in sorted(rows, key=lambda row: row.id, reverse=True):
            content = row.content
            if row.source_type == "MAPPING":
                version = re.search(r"(?:^|[_-])V(\d+(?:\.\d+)*)(?=\.|$|[_-])", row.title, re.I)
                if version:
                    content = re.sub(r"(?m)^Version: unspecified$", "Version: V" + version.group(1), content)
                # Each mapping row is an independent retrieval unit.
                lines = [line for line in content.splitlines() if re.match(r"^Sheet .+, row \d+:", line)]
                header = "\n".join(line for line in content.splitlines() if line.startswith(("Mapping document:", "Version:")))
                chunks = [header + "\n" + line for line in lines] if lines else self.splitter.split_text(content)
            else:
                chunks = self.splitter.split_text(content)
            total_chunks = len(chunks)
            for i, chunk in enumerate(chunks):
                key = (row.project_path, row.source_type, (row.source_ref or str(row.id)).replace("\\", "/").casefold(), chunk)
                if key in seen:
                    continue
                seen.add(key)
                chunk_id = f"knowledge:{row.id}:chunk:{i}"
                docs.append(Document(
                    page_content=f"{row.title}\n{chunk}",
                    metadata={
                        "knowledge_document_id": row.id,
                        "chunk_id": chunk_id,
                        "chunk_index": i,
                        "total_chunks": total_chunks,
                        # Keep the old key for compatibility with any existing callers.
                        "chunk": i,
                        "source_type": row.source_type,
                        "title": row.title,
                        "project_path": row.project_path,
                        "source_ref": row.source_ref or "",
                        # Canonical common entities are serialized so FAISS metadata
                        # remains portable while preserving cross-source lineage.
                        "entities_json": json.dumps(self._metadata_entities(row), ensure_ascii=False),
                    },
                ))

        return docs

    @staticmethod
    def _revision(docs):
        payload = ["all-MiniLM-L6-v2", "mapping-row-v2", 900, 120,
                   [(d.page_content, d.metadata) for d in docs]]
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def _primary(self, project_path):
        if self._pg_engine is None:
            url = settings.POSTGRES_DATABASE_URL
            if not url:
                raise ValueError("PostgreSQL URL required for knowledge pgvector")
            self._pg_engine = create_engine(url, pool_pre_ping=True)
        return PgVectorStore(self._pg_engine, "knowledge_ingestion", project_path)

    def _sync_vectors(self, project_path, revision, docs):
        primary = self._primary(project_path)
        primary.ensure_schema()
        embeddings = self.embeddings.embed_documents([d.page_content for d in docs]) if docs else []
        if len(embeddings) != len(docs):
            raise ValueError("Embedding count mismatch")
        records = [VectorDocument(d.metadata["chunk_id"], d.page_content, d.metadata, v)
                   for d, v in zip(docs, embeddings)]
        fallback = FaissVectorStore("knowledge_ingestion", project_path)
        fallback.replace(records, revision)
        primary.replace(records, revision)
        self._snapshots[project_path] = (revision, fallback)
        return primary, fallback

    def _search_pg(self, db, query, top_k, project_path):
        with self._lock:
            rows = (db.query(KnowledgeDocument)
                    .filter(KnowledgeDocument.project_path == project_path)
                    .filter(KnowledgeDocument.status == "ACTIVE").all())
            docs = self._chunks(rows)
            revision = self._revision(docs)
            snapshot = self._snapshots.get(project_path)
            if snapshot is None or snapshot[0] != revision:
                primary, fallback = self._sync_vectors(project_path, revision, docs)
            else:
                primary, fallback = self._primary(project_path), snapshot[1]
            embedding = self.embeddings.embed_query(query)
            k = max(1, min(int(top_k), 10))
            identifiers = {x.casefold() for x in re.findall(r"[A-Za-z_][\w]*\.[A-Za-z_][\w]*|/[A-Za-z_][\w/]*", query)}
            def exact_mapping(doc):
                if doc.metadata.get("source_type") != "MAPPING":
                    return False
                return any(token.casefold() in identifiers for token in re.findall(r"[A-Za-z_][\w]*\.[A-Za-z_][\w]*|/[A-Za-z_][\w/]*", doc.page_content.split("; mapping=", 1)[0]))
            candidate_k = len(docs) if identifiers and any(exact_mapping(d) for d in docs) else k
            candidate_k = max(k, candidate_k)
            try:
                hits, provider = FallbackVectorSearch(primary, fallback).search(embedding, candidate_k, revision)
            except StaleIndexError:
                primary, fallback = self._sync_vectors(project_path, revision, docs)
                hits, provider = FallbackVectorSearch(primary, fallback).search(embedding, candidate_k, revision)
            pairs = [(Document(page_content=h.content, metadata=h.metadata), h.score) for h in hits]
            pairs.sort(key=lambda pair: (not exact_mapping(pair[0]), pair[1]))
            result = self._format_results(query, project_path, pairs[:k])
            result["vector_provider"] = provider
            return result

    def _load_vector(self, project_path: str):
        folder = self.index_root / self._project_key(project_path)
        if not (folder / "index.faiss").exists():
            return None
        try:
            vector = FAISS.load_local(
                str(folder), self.embeddings, allow_dangerous_deserialization=True
            )
            self._vectors[project_path] = vector
            return vector
        except Exception:
            return None

    @staticmethod
    def _decode_entities(value: Any) -> dict:
        if isinstance(value, dict):
            return value
        try:
            return json.loads(value or "{}")
        except Exception:
            return {}

    @staticmethod
    def _metadata_entities(row: KnowledgeDocument) -> dict:
        try:
            metadata = json.loads(row.metadata_json or "{}")
        except Exception:
            metadata = {}
        return metadata.get("extracted") or {}

    def _sync_document_to_neo4j(self, row: KnowledgeDocument, extracted: dict) -> dict:
        if not getattr(settings, "NEO4J_ENABLED", False):
            return {"enabled": False, "status": "DISABLED"}
        try:
            from neo4j import GraphDatabase
            driver = GraphDatabase.driver(
                settings.NEO4J_URI,
                auth=(settings.NEO4J_USERNAME, settings.NEO4J_PASSWORD),
            )
            doc_id = f"knowledge:{row.id}"
            project_name = Path(row.project_path).name or row.project_path
            with driver.session(database=settings.NEO4J_DATABASE) as session:
                # Re-sync must represent the current extraction exactly.  Remove
                # document-owned knowledge edges first so stale entities from older
                # extraction rules (for example a file path without .java) are not
                # retained after /rebuild. BELONGS_TO is recreated below as well.
                session.run(
                    "MATCH (d:CodeIntelligence:KnowledgeDocument {id:$id}) "
                    "OPTIONAL MATCH (d)-[r:MENTIONS|DESCRIBES_RELEASE|BELONGS_TO]->() "
                    "DELETE r",
                    id=doc_id,
                )
                session.run(
                    "MERGE (d:CodeIntelligence:KnowledgeDocument {id:$id}) "
                    "SET d.type='KNOWLEDGE_DOCUMENT', d.name=$title, d.project=$project, "
                    "d.source_type=$source_type, d.source_ref=$source_ref",
                    id=doc_id, title=row.title, project=project_name,
                    source_type=row.source_type, source_ref=row.source_ref or "",
                )
                session.run(
                    "MERGE (p:CodeIntelligence:KnowledgeEntity {id:$id}) "
                    "SET p.type='PROJECT', p.name=$name, p.project=$name "
                    "WITH p MATCH (d:CodeIntelligence:KnowledgeDocument {id:$doc}) "
                    "MERGE (d)-[:BELONGS_TO]->(p)",
                    id=f"knowledge-project:{project_name}", name=project_name, doc=doc_id,
                )
                for jira in extracted.get("jira_ids", []):
                    session.run(
                        "MERGE (j:CodeIntelligence:KnowledgeEntity {id:$id}) "
                        "SET j.type='JIRA', j.name=$name, j.project=$project "
                        "WITH j MATCH (d:CodeIntelligence:KnowledgeDocument {id:$doc}) "
                        "MERGE (d)-[:MENTIONS]->(j)",
                        id=f"jira:{jira}", name=jira, project=project_name, doc=doc_id,
                    )
                for endpoint in extracted.get("endpoints", []):
                    session.run(
                        "MERGE (e:CodeIntelligence:KnowledgeEntity {id:$id}) "
                        "SET e.type='ENDPOINT', e.name=$name, e.project=$project "
                        "WITH e MATCH (d:CodeIntelligence:KnowledgeDocument {id:$doc}) "
                        "MERGE (d)-[:MENTIONS]->(e)",
                        id=f"endpoint:{project_name}:{endpoint}", name=endpoint,
                        project=project_name, doc=doc_id,
                    )

                common_entity_specs = {
                    "attributes": "ATTRIBUTE",
                    "scenarios": "SCENARIO",
                    "classes": "CLASS",
                    "methods": "METHOD",
                    "tests": "TEST",
                    "commits": "COMMIT",
                    "files": "FILE",
                }
                for field, entity_type in common_entity_specs.items():
                    for value in extracted.get(field, []):
                        entity_id = f"{entity_type.lower()}:{project_name}:{value}"
                        session.run(
                            "MERGE (e:CodeIntelligence:KnowledgeEntity {id:$id}) "
                            "SET e.type=$type, e.name=$name, e.project=$project "
                            "WITH e MATCH (d:CodeIntelligence:KnowledgeDocument {id:$doc}) "
                            "MERGE (d)-[:MENTIONS]->(e)",
                            id=entity_id, type=entity_type, name=value,
                            project=project_name, doc=doc_id,
                        )

                # Release-specific graph knowledge.  The document relationship
                # records provenance; JIRA -> RELEASED_IN is created only for
                # RELEASE source documents, where the document itself is the
                # evidence for that association.
                for release_name in extracted.get("release_names", []):
                    release_id = f"release:{project_name}:{release_name}"
                    session.run(
                        "MERGE (r:CodeIntelligence:KnowledgeEntity {id:$id}) "
                        "SET r.type='RELEASE', r.name=$name, r.project=$project "
                        "WITH r MATCH (d:CodeIntelligence:KnowledgeDocument {id:$doc}) "
                        "MERGE (d)-[:DESCRIBES_RELEASE]->(r)",
                        id=release_id, name=release_name, project=project_name, doc=doc_id,
                    )
                    if row.source_type == "RELEASE":
                        for jira in extracted.get("jira_ids", []):
                            session.run(
                                "MATCH (j:CodeIntelligence:KnowledgeEntity {id:$jira_id}) "
                                "MATCH (r:CodeIntelligence:KnowledgeEntity {id:$release_id}) "
                                "MERGE (j)-[:RELEASED_IN]->(r)",
                                jira_id=f"jira:{jira}", release_id=release_id,
                            )

                # Delete only knowledge entities that became completely orphaned.
                # Shared canonical entities still referenced by any document or
                # relationship are preserved.
                session.run(
                    "MATCH (e:CodeIntelligence:KnowledgeEntity) "
                    "WHERE NOT (e)--() DELETE e"
                )
            driver.close()
            return {"enabled": True, "status": "SYNCED", "document_node": doc_id}
        except Exception as exc:
            return {"enabled": True, "status": "UNAVAILABLE", "error": str(exc)}

    @staticmethod
    def _row(row: KnowledgeDocument) -> dict:
        try:
            metadata = json.loads(row.metadata_json or "{}")
        except Exception:
            metadata = {}
        return {
            "id": row.id, "source_type": row.source_type, "title": row.title,
            "project_path": row.project_path, "source_ref": row.source_ref,
            "metadata": metadata, "status": row.status,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }

    @staticmethod
    def _project_key(project_path: str) -> str:
        name = Path(project_path).name or "project"
        digest = hashlib.sha1(project_path.encode()).hexdigest()[:10]
        safe = re.sub(r"[^a-zA-Z0-9_.-]", "-", name)
        return f"{safe}-{digest}"
