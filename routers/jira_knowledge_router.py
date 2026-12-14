from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import get_db
from services.jira.jira_knowledge_service import jira_knowledge_service


router = APIRouter(prefix="/api/jira-knowledge", tags=["JIRA Knowledge"])


class JiraKnowledgeRequest(BaseModel):
    jira_id: str = Field(min_length=2)
    title: str | None = None
    requirement: str = Field(min_length=3)


@router.post("/save-index")
def save_and_index(request: JiraKnowledgeRequest, db: Session = Depends(get_db)):
    try:
        return jira_knowledge_service.save_and_index(
            db=db,
            jira_id=request.jira_id,
            title=request.title,
            requirement=request.requirement,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("")
def list_jiras(db: Session = Depends(get_db)):
    return jira_knowledge_service.list_all(db)


@router.get("/search")
def search_jiras(query: str, top_k: int = Query(5, ge=1, le=100), project_path: str | None = None, db: Session = Depends(get_db)):
    return {
        "query": query,
        "results": jira_knowledge_service.search(db, query, top_k=top_k, project_path=project_path),
    }


@router.get("/saved-issues")
def saved_issues(project_path: str = Query(..., min_length=1), project_key: str = Query(..., min_length=1),
                 query: str = "", offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200),
                 db: Session = Depends(get_db)):
    """Browse imported issues only, scoped to the requested workspace and Jira project."""
    import re
    from db_models import JiraKnowledge
    from sqlalchemy import func, or_
    scope = project_path.strip().replace("\\", "/").rstrip("/").lower()
    key = project_key.strip().upper()
    if not scope or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
        raise HTTPException(400, "Invalid workspace or Jira project key")
    rows = db.query(JiraKnowledge).filter(
        func.lower(func.rtrim(func.replace(func.trim(JiraKnowledge.project_path), "\\", "/"), "/")) == scope,
        func.upper(JiraKnowledge.jira_id).startswith(key + "-", autoescape=True))
    if query.strip():
        term = query.strip().lower()
        rows = rows.filter(or_(func.lower(JiraKnowledge.jira_id).contains(term, autoescape=True),
                               func.lower(JiraKnowledge.title).contains(term, autoescape=True)))
    total = rows.count()
    page = rows.order_by(JiraKnowledge.updated_at.desc(), JiraKnowledge.id.desc()).offset(offset).limit(limit).all()
    return {"issues": [{"key": row.jira_id, "summary": row.title or ""} for row in page],
            "total": total, "next_offset": offset + len(page) if offset + len(page) < total and page else None}
