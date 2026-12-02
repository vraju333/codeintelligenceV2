"""Opt-in vector adapters. No existing service is switched by importing this module."""
from dataclasses import dataclass
from typing import Protocol, Sequence
import json
import math


@dataclass(frozen=True)
class VectorDocument:
    id: str
    content: str
    metadata: dict
    embedding: Sequence[float]


@dataclass(frozen=True)
class VectorHit:
    id: str
    content: str
    metadata: dict
    score: float  # squared Euclidean distance; smaller is better


class VectorStore(Protocol):
    def replace(self, documents: Sequence[VectorDocument], revision: str) -> None: ...
    def search(self, embedding: Sequence[float], k: int, revision: str) -> list[VectorHit]: ...


class StaleIndexError(RuntimeError):
    pass


def vector_literal(values, dimension):
    values = [float(x) for x in values]
    if len(values) != dimension or not all(math.isfinite(x) for x in values):
        raise ValueError('Invalid embedding dimension or non-finite value')
    return json.dumps(values, allow_nan=False)


def validate_scope(collection, project):
    if not collection.strip() or not project.strip():
        raise ValueError('Explicit collection and project scope required')


class PgVectorStore:
    """Separate table from enterprise RAG; atomic scoped replacement."""
    def __init__(self, engine, collection: str, project: str, dimension: int = 384):
        validate_scope(collection, project)
        if dimension != 384:
            raise ValueError('This schema supports 384-dimensional embeddings only')
        self.engine, self.dimension = engine, dimension
        self.scope = dict(collection=collection, project=project)

    def ensure_schema(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql('CREATE EXTENSION IF NOT EXISTS vector')
            conn.exec_driver_sql('''CREATE TABLE IF NOT EXISTS ci_vector_collections (
                collection TEXT NOT NULL, project TEXT NOT NULL, revision TEXT NOT NULL,
                PRIMARY KEY(collection, project))''')
            conn.exec_driver_sql('''CREATE TABLE IF NOT EXISTS ci_vector_documents (
                collection TEXT NOT NULL, project TEXT NOT NULL, document_id TEXT NOT NULL,
                content TEXT NOT NULL, metadata JSONB NOT NULL, embedding vector(384) NOT NULL,
                PRIMARY KEY(collection, project, document_id),
                FOREIGN KEY(collection, project) REFERENCES ci_vector_collections(collection, project))''')

    def replace(self, documents, revision):
        from sqlalchemy import text
        if not revision:
            raise ValueError('Revision required')
        rows = [dict(self.scope, id=d.id, content=d.content, metadata=json.dumps(d.metadata, allow_nan=False),
                     embedding=vector_literal(d.embedding, self.dimension)) for d in documents]
        if len({r['id'] for r in rows}) != len(rows):
            raise ValueError('Duplicate document IDs')
        with self.engine.begin() as conn:
            conn.execute(text('''INSERT INTO ci_vector_collections VALUES (:collection,:project,:revision)
                ON CONFLICT(collection,project) DO UPDATE SET revision=EXCLUDED.revision'''), dict(self.scope, revision=revision))
            conn.execute(text('DELETE FROM ci_vector_documents WHERE collection=:collection AND project=:project'), self.scope)
            if rows:
                conn.execute(text('''INSERT INTO ci_vector_documents VALUES
                    (:collection,:project,:id,:content,CAST(:metadata AS jsonb),CAST(:embedding AS vector))'''), rows)

    def search(self, embedding, k, revision):
        from sqlalchemy import text
        if k < 1 or not revision:
            raise ValueError('Positive k and revision required')
        q = vector_literal(embedding, self.dimension)
        with self.engine.begin() as conn:
            actual = conn.execute(text('SELECT revision FROM ci_vector_collections WHERE collection=:collection AND project=:project FOR SHARE'), self.scope).scalar_one_or_none()
            if actual != revision:
                raise StaleIndexError('Collection revision missing or stale')
            rows = conn.execute(text('''SELECT document_id,content,metadata,
                (embedding <-> CAST(:q AS vector)) ^ 2 AS score FROM ci_vector_documents
                WHERE collection=:collection AND project=:project ORDER BY score,document_id LIMIT :k'''), dict(self.scope,q=q,k=k)).all()
            return [VectorHit(r.document_id,r.content,r.metadata,float(r.score)) for r in rows]


class FaissVectorStore:
    """In-memory adapter; legacy persisted indexes remain untouched."""
    def __init__(self, collection, project, dimension=384):
        validate_scope(collection, project)
        self.dimension = dimension
        self.snapshot = None

    def replace(self, documents, revision):
        import faiss
        import numpy as np
        if not revision:
            raise ValueError('Revision required')
        docs = tuple(documents)
        if len({d.id for d in docs}) != len(docs):
            raise ValueError('Duplicate document IDs')
        index = faiss.IndexFlatL2(self.dimension)
        if docs:
            index.add(np.asarray([json.loads(vector_literal(d.embedding,self.dimension)) for d in docs],dtype='float32'))
        self.snapshot = (revision, docs, index)

    def search(self, embedding, k, revision):
        import numpy as np
        if k < 1 or not revision:
            raise ValueError('Positive k and revision required')
        snapshot = self.snapshot
        if snapshot is None or snapshot[0] != revision:
            raise StaleIndexError('FAISS revision missing or stale')
        _, docs, index = snapshot
        q = np.asarray([json.loads(vector_literal(embedding,self.dimension))],dtype='float32')
        if not docs:
            return []
        scores, ids = index.search(q,min(k,len(docs)))
        return [VectorHit(docs[i].id,docs[i].content,docs[i].metadata,float(s)) for s,i in zip(scores[0],ids[0]) if i >= 0]


class FallbackVectorSearch:
    """Read-only routing; caller must synchronize both stores before activation."""
    def __init__(self, primary, fallback=None):
        self.primary, self.fallback = primary, fallback

    def search(self, embedding, k, revision):
        from sqlalchemy.exc import DBAPIError
        try:
            return self.primary.search(embedding,k,revision), 'pgvector'
        except DBAPIError as exc:
            # Do not hide SQL/schema/permission errors or stale indexes.
            state = getattr(exc.orig,'sqlstate',None) or getattr(exc.orig,'pgcode',None) or ''
            if self.fallback is None or not (exc.connection_invalidated or state.startswith('08')):
                raise
            return self.fallback.search(embedding,k,revision), 'faiss'
