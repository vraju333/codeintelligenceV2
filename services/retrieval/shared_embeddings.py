"""One lazily initialized embedding model per process; no project data cached."""
from threading import RLock

_lock = RLock()
_model = None

def shared_embeddings():
    global _model
    with _lock:
        if _model is None:
            from langchain_huggingface import HuggingFaceEmbeddings
            _model = HuggingFaceEmbeddings(model_name="sentence-transformers/all-MiniLM-L6-v2")
        return _model
