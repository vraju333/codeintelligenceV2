from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy.orm import Session

from database import get_db

from services.rag.rag_service import RagService, SourceIndexNotReady
from services.scenario.scenario_service import ScenarioService


router = APIRouter(
    prefix="/api/rag",
    tags=["RAG"]
)

rag_service = RagService()
scenario_service = ScenarioService()


@router.post("/index")
def index_project(db: Session = Depends(get_db)):
    result = rag_service.index_project()
    result["scenario_sync"] = scenario_service.sync_discovered_operations(db)
    return result


@router.get("/search")
def search_code(
    query: str = Query(...),
    top_k: int = Query(5, ge=1, le=100),
    project_path: str | None = Query(None)
):
    try:
        results = rag_service.search(query=query, top_k=top_k, project_path=project_path)
    except SourceIndexNotReady as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "query": query,
        "vector_provider": "pgvector",
        "results": results,
        "index_status": rag_service.index_status(project_path),
        "freshness": "last_published_sync"
    }


@router.post('/index/start')
def start_source_index(project_path: str | None = Query(None)):
    return rag_service.start_index(project_path)


@router.get('/index/status')
def source_index_status(project_path: str | None = Query(None)):
    return rag_service.index_status(project_path)
