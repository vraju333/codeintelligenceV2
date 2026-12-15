from __future__ import annotations

import logging
import threading
import time
import base64
import hashlib
import json
import re
import zipfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from sqlalchemy.orm import Session

from config import settings
from db_models import (JiraKnowledge, KnowledgeDocument, KnowledgeSyncItem,
                       KnowledgeSyncRun, KnowledgeSyncSource)
from services.jira.jira_knowledge_service import JiraKnowledgeService
from services.knowledge.file_text_extractor import FileTextExtractor
from services.knowledge.knowledge_ingestion_service import KnowledgeIngestionService
from services.lineage.mapping_intelligence_service import MappingIntelligenceService


logger = logging.getLogger(__name__)
_sync_lock = threading.RLock()

class EnterpriseKnowledgeSyncService:
    SOURCE_TYPES = {"JIRA", "DOCUMENT_FOLDER", "MAPPING_FOLDER", "TEST_SUITE_FOLDER"}

    @staticmethod
    def normalize_project_path(value: str | None) -> str:
        return MappingIntelligenceService.normalize_project_path(value)

    def __init__(self) -> None:
        self.extractor = FileTextExtractor()
        self.knowledge = KnowledgeIngestionService()
        self.mapping = MappingIntelligenceService()
        self.jira_knowledge = JiraKnowledgeService()

    @staticmethod
    def _project_path() -> str:
        value = getattr(settings, "PYTHON_PROJECT_PATH", None) or getattr(settings, "JAVA_PROJECT_PATH", None) or "ACTIVE_PROJECT"
        try:
            return str(Path(str(value)).expanduser().resolve())
        except Exception:
            return str(value)

    @staticmethod
    def _enabled(row: KnowledgeSyncSource) -> bool:
        return str(row.enabled or "true").lower() == "true"

    @staticmethod
    def _source_dict(row: KnowledgeSyncSource) -> dict[str, Any]:
        try:
            config = json.loads(row.config_json or "{}")
        except Exception:
            config = {}
        # Never return secrets. Connector credentials live in environment/configuration.
        return {"id": row.id, "name": row.name, "source_type": row.source_type,
                "location": row.location, "project_path": row.project_path,
                "config": config, "enabled": EnterpriseKnowledgeSyncService._enabled(row),
                "last_cursor": row.last_cursor, "last_sync_at": row.last_sync_at,
                "last_status": row.last_status, "last_error": row.last_error}

    def register(self, db: Session, *, name: str, source_type: str, location: str | None = None,
                 config: dict[str, Any] | None = None, enabled: bool = True, project_path: str | None = None) -> dict[str, Any]:
        source_type = str(source_type or "").strip().upper()
        if source_type not in self.SOURCE_TYPES:
            raise ValueError("source_type must be JIRA, DOCUMENT_FOLDER, MAPPING_FOLDER or TEST_SUITE_FOLDER")
        name = str(name or "").strip()
        if not name:
            raise ValueError("name is required")
        row = db.query(KnowledgeSyncSource).filter(KnowledgeSyncSource.name == name).first()
        if row is None:
            row = KnowledgeSyncSource(name=name, source_type=source_type)
            db.add(row)
        row.source_type = source_type
        row.location = str(location or "").strip() or None
        project_key = str((config or {}).get("project_key") or "").strip().upper()
        if source_type != "JIRA" and not project_path:
            raise ValueError("Explicit project_path is required for folder sources")
        # The Jira key identifies the remote Jira project; project_path identifies
        # the LOCAL code project. Never replace a supplied code path with jira://.
        supplied_scope = str(project_path or "").strip()
        if source_type == "JIRA" and supplied_scope.lower().startswith("jira://"):
            supplied_scope = ""  # Legacy logical scope is not a code checkout.
        scope = supplied_scope or (f"jira://{project_key}" if source_type == "JIRA" and project_key else "")
        if not scope:
            raise ValueError("An explicit project_path or Jira project_key is required")
        # Reject duplicate new associations; allow existing legacy rows to be edited.
        if source_type == "JIRA" and project_key and not row.id:
            for existing in db.query(KnowledgeSyncSource).filter(KnowledgeSyncSource.source_type == "JIRA").all():
                try:
                    other_key = str(json.loads(existing.config_json or "{}").get("project_key") or "").upper()
                except (ValueError, TypeError):
                    other_key = ""
                if (other_key == project_key and
                    str(existing.project_path or "").replace("\\", "/").rstrip("/").lower() ==
                    scope.replace("\\", "/").rstrip("/").lower()):
                    raise ValueError(f"Jira project {project_key} is already registered for this code project as source {existing.id}")
        old_scope = row.project_path
        if old_scope and old_scope != scope:
            # Keep checkpoint rows and audit runs; force Jira reprocessing even
            # when the remote issue's updated timestamp has not changed.
            row.last_cursor = None
            row.last_status = "REINDEX_REQUIRED"
        row.project_path = scope
        row.config_json = json.dumps(config or {}, ensure_ascii=False)
        row.enabled = "true" if enabled else "false"
        db.commit(); db.refresh(row)
        return {"status": "REGISTERED", "source": self._source_dict(row)}

    def ensure_default_sources(self, db: Session) -> list[dict[str, Any]]:
        configured: list[dict[str, Any]] = []
        if settings.JIRA_LIVE_ENABLED and settings.JIRA_BASE_URL and not db.query(KnowledgeSyncSource).filter_by(name="JIRA").first():
            configured.append(self.register(db, name="JIRA", source_type="JIRA", location=settings.JIRA_BASE_URL,
                                            config={"jql": settings.JIRA_SYNC_JQL})["source"])
        if settings.KNOWLEDGE_DOCUMENT_FOLDER and not db.query(KnowledgeSyncSource).filter_by(name="Documents").first():
            configured.append(self.register(db, name="Documents", source_type="DOCUMENT_FOLDER",
                                            location=settings.KNOWLEDGE_DOCUMENT_FOLDER, project_path=self._project_path())["source"])
        if settings.KNOWLEDGE_MAPPING_FOLDER and not db.query(KnowledgeSyncSource).filter_by(name="Mappings").first():
            configured.append(self.register(db, name="Mappings", source_type="MAPPING_FOLDER",
                                            location=settings.KNOWLEDGE_MAPPING_FOLDER, project_path=self._project_path())["source"])
        return configured

    def list_sources(self, db: Session) -> dict[str, Any]:
        rows = db.query(KnowledgeSyncSource).order_by(KnowledgeSyncSource.id).all()
        return {"auto_sync_enabled": settings.KNOWLEDGE_AUTO_SYNC_ENABLED,
                "interval_seconds": settings.KNOWLEDGE_SYNC_INTERVAL_SECONDS,
                "sources": [self._source_dict(x) for x in rows]}

    def sync_all(self, db: Session, trigger: str = "MANUAL", project_path: str | None = None) -> dict[str, Any]:
        return self._sync_all_locked(db, trigger, project_path)

    def _sync_all_locked(self, db: Session, trigger: str = "MANUAL", project_path: str | None = None) -> dict[str, Any]:
        sources = db.query(KnowledgeSyncSource).order_by(KnowledgeSyncSource.id).all()
        results = []
        changed = False
        for source in sources:
            if project_path and str(source.project_path or "").replace("\\", "/").rstrip("/").casefold() != str(project_path).replace("\\", "/").rstrip("/").casefold():
                continue
            if not self._enabled(source):
                continue
            result = self.sync_source(db, source.id, trigger=trigger, rebuild_indexes=False)
            results.append(result)
            changed = changed or (result.get("created", 0) + result.get("updated", 0) + result.get("deactivated", 0) > 0)
        with _sync_lock:
            indexes = self._refresh_indexes(db) if changed else {"status": "UNCHANGED"}
        return {"status": "SYNCED", "trigger": trigger, "sources": results, "indexes": indexes}

    def sync_source(self, db: Session, source_id: int, trigger: str = "MANUAL", rebuild_indexes: bool = True, progress=None, reconcile_traceability: bool = True) -> dict[str, Any]:
        if progress: progress("Waiting for synchronization lock")
        with _sync_lock:
            return self._sync_source_locked(db, source_id, trigger, rebuild_indexes, progress, reconcile_traceability)

    def _sync_source_locked(self, db: Session, source_id: int, trigger: str = "MANUAL", rebuild_indexes: bool = True, progress=None, reconcile_traceability: bool = True) -> dict[str, Any]:
        started = time.monotonic()
        def stage(message):
            logger.warning("Knowledge sync source=%s stage=%s elapsed=%.2fs", source_id, message, time.monotonic()-started)
            if progress: progress(message)
        stage("Loading source")
        source = db.query(KnowledgeSyncSource).filter(KnowledgeSyncSource.id == source_id).first()
        if source is None:
            raise ValueError(f"Knowledge sync source {source_id} was not found")
        if source.source_type in {"MAPPING_FOLDER", "DOCUMENT_FOLDER", "TEST_SUITE_FOLDER"}:
            others = db.query(KnowledgeSyncSource).filter(
                KnowledgeSyncSource.id != source.id,
                KnowledgeSyncSource.source_type == source.source_type,
                KnowledgeSyncSource.location == source.location
            ).all()
            if any(self._enabled(other) and other.project_path != source.project_path for other in others):
                raise ValueError("Another enabled source uses this folder for a different project. Disable it first.")
        run = KnowledgeSyncRun(source_id=source.id, trigger=trigger, status="RUNNING")
        db.add(run); db.commit(); db.refresh(run)
        try:
            stage("Fetching and importing knowledge")
            if source.source_type == "JIRA": result = self._sync_jira(db, source)
            elif source.source_type == "DOCUMENT_FOLDER": result = self._sync_document_folder(db, source)
            elif source.source_type == "MAPPING_FOLDER": result = self._sync_mapping_folder(db, source)
            elif source.source_type == "TEST_SUITE_FOLDER": result = self._sync_test_suite_folder(db, source)
            else: raise ValueError(f"Unsupported source type {source.source_type}")
            for key in ("discovered", "created", "updated", "skipped", "failed"):
                setattr(run, "created_count" if key == "created" else "updated_count" if key == "updated" else "skipped_count" if key == "skipped" else "failed_count" if key == "failed" else "discovered", int(result.get(key, 0)))
            run.status = result.get("status", "SUCCESS"); run.details_json = json.dumps(result, default=str, ensure_ascii=False); run.completed_at = datetime.utcnow()
            source.last_sync_at = datetime.utcnow(); source.last_status = result.get("status", "SUCCESS")
            source.last_error = "; ".join(f"{item.get('file')}: {item.get('error')}" for item in result.get("errors", [])) or None
            db.commit()
            if rebuild_indexes and result.get("created", 0) + result.get("updated", 0) + result.get("deactivated", 0) > 0:
                stage("Refreshing knowledge indexes")
                result["indexes"] = self._refresh_indexes(db)
            if source.source_type == "JIRA" and rebuild_indexes:
                try:
                    stage("Updating graph ownership")
                    from services.cross_project.engineering_knowledge_graph_service import EngineeringKnowledgeGraphService
                    result["graph_ownership"] = EngineeringKnowledgeGraphService().ensure_jira_project_links(db, source.project_path)
                except Exception as graph_error:
                    result["graph_ownership"] = {"status": "FAILED", "error": str(graph_error)}
            if source.source_type == "JIRA" and rebuild_indexes and reconcile_traceability:
                try:
                    stage("Reconciling implementation traceability")
                    from services.knowledge.requirement_traceability_service import RequirementTraceabilityService
                    result["implementation_traceability"] = RequirementTraceabilityService().reconcile(db, source.project_path)
                except Exception as trace_error:
                    result["implementation_traceability"] = {"status": "FAILED", "error": str(trace_error)}
            if source.source_type == "JIRA" and rebuild_indexes and not reconcile_traceability:
                result["implementation_traceability"] = {"status": "DEFERRED", "reason": "Full repository reconciliation is separate from knowledge import"}
            stage("Completed")
            return {"source_id": source.id, "source": source.name, "source_type": source.source_type, **result}
        except Exception as exc:
            logger.exception("Knowledge source %s synchronization failed", source_id)
            db.rollback()
            run = db.query(KnowledgeSyncRun).filter(KnowledgeSyncRun.id == run.id).first()
            source = db.query(KnowledgeSyncSource).filter(KnowledgeSyncSource.id == source_id).first()
            if run:
                run.status = "FAILED"; run.failed_count = 1; run.details_json = json.dumps({"error": str(exc)}); run.completed_at = datetime.utcnow()
            if source:
                source.last_sync_at = datetime.utcnow(); source.last_status = "FAILED"; source.last_error = str(exc)
            db.commit()
            return {"source_id": source_id, "source": getattr(source, "name", None), "status": "FAILED", "error": str(exc), "created": 0, "updated": 0, "skipped": 0, "failed": 1}

    def _checkpoint(self, db: Session, source_id: int, external_id: str) -> KnowledgeSyncItem | None:
        return db.query(KnowledgeSyncItem).filter(KnowledgeSyncItem.source_id == source_id,
                                                  KnowledgeSyncItem.external_id == external_id).first()

    def _save_checkpoint(self, db: Session, source_id: int, external_id: str, token: str | None,
                         content_hash: str | None, local_ref: str | None) -> None:
        row = self._checkpoint(db, source_id, external_id)
        if row is None:
            row = KnowledgeSyncItem(source_id=source_id, external_id=external_id); db.add(row)
        row.version_token = token; row.content_hash = content_hash; row.local_ref = local_ref
        row.status = "ACTIVE"; row.last_seen_at = datetime.utcnow()

    @staticmethod
    def _adf_text(value: Any) -> str:
        if value is None: return ""
        if isinstance(value, str): return value
        if isinstance(value, list): return "\n".join(EnterpriseKnowledgeSyncService._adf_text(x) for x in value)
        if isinstance(value, dict):
            text = str(value.get("text") or "")
            children = EnterpriseKnowledgeSyncService._adf_text(value.get("content") or [])
            return " ".join(x for x in (text, children) if x).strip()
        return str(value)

    def _jira_request(self, path: str, payload: dict[str, Any] | None = None, *, base_url: str | None = None, anonymous: bool = False) -> dict[str, Any]:
        base = (base_url or settings.JIRA_BASE_URL).rstrip("/")
        headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "CodeIntelligence/KnowledgeSync"}
        if not anonymous and (settings.JIRA_EMAIL or settings.JIRA_API_TOKEN):
            if not settings.JIRA_EMAIL or not settings.JIRA_API_TOKEN:
                raise ValueError("Set both JIRA_EMAIL and JIRA_API_TOKEN")
            raw = f"{settings.JIRA_EMAIL}:{settings.JIRA_API_TOKEN}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
        data = json.dumps(payload).encode() if payload is not None else None
        req = Request(base + path, headers=headers, data=data, method="POST" if data is not None else "GET")
        try:
            with urlopen(req, timeout=30) as response: return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Jira sync failed ({exc.code}): {body[:700]}") from exc
        except URLError as exc:
            raise RuntimeError(f"Unable to connect to Jira: {exc.reason}") from exc

    @staticmethod
    def _jira_timestamp(value: str) -> datetime:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)

    def _sync_jira(self, db: Session, source: KnowledgeSyncSource) -> dict[str, Any]:
        if not settings.JIRA_LIVE_ENABLED: raise ValueError("JIRA_LIVE_ENABLED=true is required")
        config = json.loads(source.config_json or "{}")
        project_key = str(config.get("project_key") or "").strip().upper()
        if project_key and not re.fullmatch(r"[A-Z][A-Z0-9_]{1,20}", project_key):
            raise ValueError("Invalid Jira project key")
        base_jql = (f"project = {project_key} ORDER BY updated DESC" if project_key
                    else str(config.get("jql") or settings.JIRA_SYNC_JQL or "ORDER BY updated DESC").strip())
        # JiraKnowledge uses jira_id as a global key. Two active connectors
        # importing the same Jira project into different code scopes would
        # overwrite each other's project_path on every scheduled sync.
        effective_key = project_key
        if not effective_key:
            match = re.search(r"\bproject\s*=\s*['\"]?([A-Z][A-Z0-9_]{1,20})", base_jql, re.I)
            if match:
                effective_key = match.group(1).upper()
        if effective_key:
            def norm_scope(v: str | None) -> str:
                return str(v or "").replace("\\", "/").rstrip("/").casefold()
            for other in db.query(KnowledgeSyncSource).filter(KnowledgeSyncSource.source_type == "JIRA").all():
                if other.id == source.id or not self._enabled(other):
                    continue
                try:
                    other_config = json.loads(other.config_json or "{}")
                except (ValueError, TypeError):
                    other_config = {}
                other_key = str(other_config.get("project_key") or "").strip().upper()
                if not other_key:
                    other_jql = str(other_config.get("jql") or "")
                    m = re.search(r"\bproject\s*=\s*['\"]?([A-Z][A-Z0-9_]{1,20})", other_jql, re.I)
                    other_key = m.group(1).upper() if m else ""
                if other_key == effective_key and norm_scope(other.project_path) != norm_scope(source.project_path):
                    raise ValueError(
                        f"Jira project {effective_key} has active sources {source.id} and {other.id} "
                        "assigned to different code projects. Disable or correct the wrong source; "
                        "sync stopped to protect project isolation."
                    )
        # One bounded bootstrap per source, then an uncapped incremental window.
        # Reuse existing checkpoints, including those from the previous import policy.
        bootstrap = config.get("jira_recent_bootstrap_complete") is not True or not source.last_cursor
        cursor = None if bootstrap else source.last_cursor
        predicate = re.split(r"\border\s+by\b", base_jql, maxsplit=1, flags=re.I)[0].strip()
        if cursor:
            # Jira date fields accept epoch milliseconds; overlap one minute to
            # cover timestamp precision and boundary ties, independent of Jira timezone.
            boundary = int((self._jira_timestamp(cursor) - timedelta(minutes=1)).timestamp() * 1000)
            constraint = f"updated >= {boundary}"
            predicate = f"({predicate}) AND {constraint}" if predicate else constraint
        jql = (predicate + " " if predicate else "") + "ORDER BY updated DESC, key DESC"
        from urllib.parse import urlsplit
        base_url = str(source.location or settings.JIRA_BASE_URL).strip().rstrip("/")
        apache = urlsplit(base_url).hostname == "issues.apache.org"
        api_version = str(config.get("api_version") or (2 if apache else 3))
        if api_version not in {"2", "3"}:
            raise ValueError("Jira api_version must be 2 or 3")
        anonymous = config.get("anonymous", apache)
        if not isinstance(anonymous, bool):
            raise ValueError("Jira anonymous must be a boolean")
        if not anonymous and base_url != settings.JIRA_BASE_URL.rstrip("/"):
            raise ValueError("Refusing to send global Jira credentials to a different source URL")
        initial_limit = int(config.get("initial_max_issues", 200))
        if initial_limit < 1:
            raise ValueError("Jira initial_max_issues must be positive")
        limit = initial_limit if bootstrap else 0
        issues: list[dict[str, Any]] = []
        next_token = None
        seen_tokens = set()
        start_at = 0
        seen_keys = set()
        page_count = 0
        fetch_started = time.monotonic()
        while True:
            page_count += 1
            if page_count > 100 or time.monotonic() - fetch_started > 120:
                raise RuntimeError("Jira pagination safety budget exceeded; checkpoint retained")
            logger.warning("Jira source=%s fetching page=%s mode=%s", source.id, page_count, "INITIAL_RECENT" if bootstrap else "INCREMENTAL")
            payload: dict[str, Any] = {"jql": jql, "maxResults": min(100, limit - len(issues)) if limit else 100,
                "fields": ["summary","description","status","issuetype","components","labels","priority","fixVersions","created","updated"]}
            if api_version == "2":
                payload["startAt"] = start_at
            elif next_token:
                payload["nextPageToken"] = next_token
            page = self._jira_request("/rest/api/2/search" if api_version == "2" else "/rest/api/3/search/jql", payload,
                                      base_url=base_url, anonymous=anonymous)
            if not isinstance(page, dict) or not isinstance(page.get("issues"), list):
                raise RuntimeError("Invalid Jira search response: missing issues list")
            batch = page["issues"]
            if any(not isinstance(issue, dict) or not issue.get("key") for issue in batch):
                raise RuntimeError("Invalid Jira search response: issue key missing")
            keys = [str(issue["key"]).upper() for issue in batch]
            if len(set(keys)) != len(keys) or seen_keys.intersection(keys):
                raise RuntimeError("Jira pagination returned duplicate issues; checkpoint retained")
            seen_keys.update(keys)
            issues.extend(batch[:limit-len(issues)] if limit else batch)
            logger.warning("Jira source=%s page=%s received=%s accumulated=%s elapsed=%.2fs", source.id, page_count, len(batch), len(issues), time.monotonic()-fetch_started)
            if limit and len(issues) >= limit:
                break
            if api_version == "2":
                total = page.get("total")
                if not isinstance(total, int):
                    raise RuntimeError("Invalid Jira v2 search response: missing total")
                start_at += len(batch)
                if start_at >= total:
                    break
                if not batch:
                    raise RuntimeError("Jira pagination stopped before reaching total")
            else:
                next_token = page.get("nextPageToken")
                if not next_token:
                    break
                if next_token in seen_tokens:
                    raise RuntimeError("Jira returned a repeated pagination token")
                seen_tokens.add(next_token)
        logger.warning("Jira source=%s importing %s issues", source.id, len(issues))
        created=updated=skipped=0; newest=None if bootstrap else source.last_cursor
        for issue in issues:
            key=str(issue.get("key") or "").upper(); fields=issue.get("fields") or {}; changed=str(fields.get("updated") or "")
            if not key: continue
            remote_updated = self._jira_timestamp(changed)
            changed = remote_updated.isoformat()
            if not newest or remote_updated > self._jira_timestamp(newest): newest = changed
            cp=self._checkpoint(db,source.id,key)
            existing_jira = db.query(JiraKnowledge).filter(JiraKnowledge.jira_id == key).first()
            # A shared JiraKnowledge row is keyed by issue ID, not (project, issue).
            # Skip only when the checkpoint and the stored row both match this scope.
            # A second active source for the same Jira project under another code
            # project is unsafe and must be resolved before synchronization.
            if (cp and cp.version_token and self._jira_timestamp(cp.version_token) == remote_updated and existing_jira and
                str(existing_jira.project_path or "").replace("\\", "/").rstrip("/").casefold() ==
                str(source.project_path or "").replace("\\", "/").rstrip("/").casefold()):
                existing_jira.updated_at = remote_updated.replace(tzinfo=None)
                skipped += 1
                continue
            title=str(fields.get("summary") or "")
            description=self._adf_text(fields.get("description"))
            extras={"status": (fields.get("status") or {}).get("name"), "issue_type": (fields.get("issuetype") or {}).get("name"),
                    "labels": fields.get("labels") or [], "components": [x.get("name") for x in fields.get("components") or []],
                    "fix_versions": [x.get("name") for x in fields.get("fixVersions") or []]}
            requirement=(description + "\n\nJira metadata: " + json.dumps(extras, ensure_ascii=False)).strip()
            row=db.query(JiraKnowledge).filter(JiraKnowledge.jira_id == key).first()
            if row is None:
                row=JiraKnowledge(jira_id=key,title=title,requirement=requirement,project_path=source.project_path); db.add(row); created += 1
            else:
                row.title=title; row.requirement=requirement; row.project_path=source.project_path; updated += 1
            row.updated_at = remote_updated.replace(tzinfo=None)
            if fields.get("created"):
                row.created_at = self._jira_timestamp(fields["created"]).replace(tzinfo=None)
            self._save_checkpoint(db,source.id,key,changed,hashlib.sha256(requirement.encode()).hexdigest(),key)
        if bootstrap:
            # Restore remote ordering for previously imported issues outside the new window.
            for cp, row in db.query(KnowledgeSyncItem, JiraKnowledge).join(
                JiraKnowledge, JiraKnowledge.jira_id == KnowledgeSyncItem.external_id
            ).filter(KnowledgeSyncItem.source_id == source.id,
                     JiraKnowledge.project_path == source.project_path).all():
                if cp.version_token:
                    row.updated_at = self._jira_timestamp(cp.version_token).replace(tzinfo=None)
            config["jira_recent_bootstrap_complete"] = True
            source.config_json = json.dumps(config, ensure_ascii=False)
        source.last_cursor=newest; db.commit()
        # Jira vector search checks the persisted corpus revision on every search.
        # Avoid a second full embedding pass during synchronization.
        logger.warning("Jira source=%s imported created=%s updated=%s skipped=%s; Jira vector refresh on demand", source.id, created, updated, skipped)
        return {"status":"SUCCESS","discovered":len(issues),"created":created,"updated":updated,"skipped":skipped,"failed":0,"cursor":newest,"sync_mode":"INITIAL_RECENT" if bootstrap else "INCREMENTAL"}

    def _sync_document_folder(self, db: Session, source: KnowledgeSyncSource) -> dict[str, Any]:
        folder=Path(str(source.location or "")).expanduser()
        if not folder.exists() or not folder.is_dir(): raise ValueError(f"Document folder does not exist: {folder}")
        files=[p for p in folder.rglob("*") if p.is_file() and not p.name.startswith("~$") and p.suffix.lower() in self.extractor.SUPPORTED_EXTENSIONS]
        created=updated=skipped=failed=0
        rows_imported = 0
        errors = []
        for file in files:
            try:
                data=file.read_bytes(); digest=hashlib.sha256(data).hexdigest(); external=str(file.resolve())
                cp=self._checkpoint(db,source.id,external)
                if cp and cp.content_hash == digest and cp.status == "ACTIVE": cp.last_seen_at=datetime.utcnow(); skipped += 1; continue
                content=self.extractor.extract(file.name,data)
                previous=db.query(KnowledgeDocument).filter(KnowledgeDocument.source_ref == external, KnowledgeDocument.project_path == source.project_path, KnowledgeDocument.status == "ACTIVE").all()
                for row in previous: row.status="SUPERSEDED"
                result=self.knowledge.ingest(db,source_type="REQUIREMENT",title=file.stem,content=content,source_ref=external,
                    project_path=source.project_path, metadata={"sync":{"source_id":source.id,"source_name":source.name,"file_name":file.name,"modified_ns":file.stat().st_mtime_ns,"sha256":digest}})
                self._save_checkpoint(db,source.id,external,str(file.stat().st_mtime_ns),digest,str((result.get("document") or {}).get("id")))
                if cp: updated += 1
                else: created += 1
            except Exception as exc:
                db.rollback()
                failed += 1
                errors.append({"file": file.name, "error": str(exc)})
        # Folder-authoritative reconciliation: a successful scan deactivates
        # documents whose source files no longer exist. Preserve history.
        deactivated = 0
        if not errors:
            seen = {str(p.resolve()) for p in files}
            checkpoints = db.query(KnowledgeSyncItem).filter(
                KnowledgeSyncItem.source_id == source.id).all()
            for checkpoint in checkpoints:
                if checkpoint.external_id in seen:
                    continue
                active_docs = db.query(KnowledgeDocument).filter(
                    KnowledgeDocument.source_ref == checkpoint.external_id,
                    KnowledgeDocument.project_path == source.project_path,
                    KnowledgeDocument.status == "ACTIVE").all()
                for doc in active_docs:
                    # Do not deactivate unrelated documents with the same path.
                    try:
                        metadata = json.loads(doc.metadata_json or "{}")
                    except (TypeError, ValueError):
                        metadata = {}
                    owner = (metadata.get("sync") or {}).get("source_id")
                    if str(owner) != str(source.id):
                        continue
                    doc.status = "INACTIVE"
                    deactivated += 1
                checkpoint.status = "INACTIVE"
        db.commit()
        return {"status":"SUCCESS" if not failed else "PARTIAL","discovered":len(files),"created":created,"updated":updated,"skipped":skipped,"failed":failed,
                "rows_imported":rows_imported,"deactivated":deactivated,"errors":errors}

    def _sync_test_suite_folder(self, db: Session, source: KnowledgeSyncSource) -> dict[str, Any]:
        """Reconcile folder membership without deleting historical QA evidence."""
        from services.knowledge.test_suite_service import TestSuiteService, SUPPORTED, normalize_project_path

        folder = Path(str(source.location or "")).expanduser()
        if not folder.is_dir():
            raise ValueError(f"Test suite folder does not exist: {folder}")
        files = sorted(p for p in folder.rglob("*")
                       if p.is_file() and p.suffix.lower() in SUPPORTED
                       and not p.name.startswith("~$"))
        service = TestSuiteService()
        counts = dict(discovered=len(files), created=0, updated=0, skipped=0,
                      failed=0, rows_imported=0, deactivated=0, reactivated=0)
        errors = []
        seen = {str(p.resolve()) for p in files}
        for file in files:
            try:
                data = file.read_bytes()
                ref = str(file.resolve())
                cp = self._checkpoint(db, source.id, ref)
                digest = hashlib.sha256(data).hexdigest()
                active = next((doc for doc in db.query(KnowledgeDocument).filter(
                    KnowledgeDocument.source_ref == ref,
                    KnowledgeDocument.source_type == "TEST",
                    KnowledgeDocument.status == "ACTIVE").all()
                    if normalize_project_path(doc.project_path) == normalize_project_path(source.project_path)), None)
                if cp and cp.content_hash == digest and active:
                    cp.status = "ACTIVE"
                    cp.last_seen_at = datetime.utcnow()
                    counts["skipped"] += 1
                    continue
                result = service.ingest(
                    db, filename=file.name, data=data, project_path=source.project_path,
                    source_ref=ref, source_kind="FOLDER", source_id=source.id)
                if result["status"] == "NO_TEST_CASES":
                    # A file with no recognized test cases is not an imported test document.
                    # Record its checksum so it can be reported as skipped, not silently lost.
                    self._save_checkpoint(db, source.id, ref, str(file.stat().st_mtime_ns), digest, None)
                    counts["skipped"] += 1
                    continue
                if result["status"] == "UNCHANGED":
                    counts["skipped"] += 1
                    self._save_checkpoint(db, source.id, ref, str(file.stat().st_mtime_ns), digest,
                                          str(active.id) if active else None)
                    continue
                counts["rows_imported"] += result.get("cases", 0)
                counts["updated" if cp else "created"] += 1
                if cp and cp.status == "INACTIVE":
                    counts["reactivated"] += 1
                self._save_checkpoint(
                    db, source.id, ref, str(file.stat().st_mtime_ns), digest,
                    str(result.get("document_id")))
                checkpoint = self._checkpoint(db, source.id, ref)
                if checkpoint:
                    checkpoint.status = "ACTIVE"
            except Exception as exc:
                db.rollback()
                counts["failed"] += 1
                errors.append({"file": file.name, "error": str(exc)})

        # Only reconcile after a complete, error-free scan: an unreadable file
        # must not cause unrelated test evidence to disappear.
        if not errors:
            checkpoints = db.query(KnowledgeSyncItem).filter(
                KnowledgeSyncItem.source_id == source.id).all()
            missing = [cp for cp in checkpoints if cp.external_id not in seen]
            for cp in missing:
                # Checkpoints are scoped to the source, not the entire project.
                docs = [doc for doc in db.query(KnowledgeDocument).filter(
                    KnowledgeDocument.source_ref == cp.external_id,
                    KnowledgeDocument.source_type == "TEST",
                    KnowledgeDocument.status == "ACTIVE").all()
                    if normalize_project_path(doc.project_path) == normalize_project_path(source.project_path)]
                for doc in docs:
                    meta = json.loads(doc.metadata_json or "{}")
                    # Never deactivate independently imported JIRA evidence.
                    if meta.get("source_kind") != "FOLDER":
                        continue
                    owner = meta.get("source_id")
                    if owner is not None and str(owner) != str(source.id):
                        continue
                    doc.status = "INACTIVE"
                    counts["deactivated"] += 1
                cp.status = "INACTIVE"
        db.commit()
        return {"status": "PARTIAL" if errors else "SUCCESS", **counts, "errors": errors}

    @staticmethod
    def _normalize_mapping_project(value: str | None) -> str:
        # Compare Windows and POSIX spellings consistently without requiring
        # a MappingIntelligenceService method that does not exist.
        return str(value or "").strip().replace("/", "\\").rstrip("\\").casefold()

    @staticmethod
    def _mapping_identity(file: Path) -> tuple[str, str | None]:
        match=re.search(r"(?:^|[_ .-])(V\d+(?:\.\d+)*)\b",file.stem,flags=re.I)
        version=match.group(1).upper() if match else None
        family=re.sub(r"(?:^|[_ .-])V\d+(?:\.\d+)*\b","",file.stem,flags=re.I).strip(" _.-") or file.stem
        return family,version

    def _sync_mapping_folder(self, db: Session, source: KnowledgeSyncSource) -> dict[str, Any]:
        """Folder-authoritative incremental reconciliation; never delete mapping evidence."""
        from db_models import MappingDocument
        folder = Path(str(source.location or "")).expanduser()
        if not folder.is_dir():
            raise ValueError(f"Mapping folder does not exist: {folder}")
        files = sorted((p for p in folder.rglob("*") if p.is_file() and
                        not p.name.startswith("~$") and p.suffix.lower() in {".xlsx", ".xlsm"}),
                       key=lambda p: str(p).casefold())
        created = updated = skipped = failed = rows_imported = 0
        errors = []
        scope = self.mapping.normalize_project_path(source.project_path)
        if not scope:
            raise ValueError("Mapping source has no project_path")
        for file in files:
            try:
                if not zipfile.is_zipfile(file):
                    raise ValueError("Not a valid Excel workbook")
                content = file.read_bytes()
                digest = hashlib.sha256(content).hexdigest()
                external = str(file.resolve())
                cp = self._checkpoint(db, source.id, external)
                candidates = [d for d in db.query(MappingDocument).filter(
                    MappingDocument.checksum_sha256 == digest, MappingDocument.status == "ACTIVE").all()
                    if self.mapping.normalize_project_path(d.project_path) == scope
                    and str(d.source_ref or "").replace("/", "\\").casefold() == external.replace("/", "\\").casefold()
                    and d.row_count > 0]
                if candidates:
                    selected = max(candidates, key=lambda d: d.id)
                    self._save_checkpoint(db, source.id, external, str(file.stat().st_mtime_ns), digest, str(selected.id))
                    skipped += 1
                    continue
                family, version = self._mapping_identity(file)
                result = self.mapping.import_excel(db, filename=file.name, content=content,
                    title=file.stem, document_version=version, mapping_family=family,
                    source_ref=external, project_path=source.project_path)
                imported = result.get("document") or {}
                rows_imported += int(result.get("rows_imported") or 0)
                self._save_checkpoint(db, source.id, external, str(file.stat().st_mtime_ns),
                                      digest, str(imported.get("id") or ""))
                if result.get("status") == "ALREADY_IMPORTED":
                    skipped += 1
                elif cp:
                    updated += 1
                else:
                    created += 1
            except Exception as exc:
                db.rollback()
                failed += 1
                errors.append({"file": str(file), "error": str(exc)})
        # Archive identical imports and normalize paths without deleting history.
        reconciliation = self.mapping.reconcile_project_records(db, source.project_path)
        db.commit()
        return {"status": "SUCCESS" if not failed else "PARTIAL", "discovered": len(files),
                "created": created, "updated": updated, "skipped": skipped, "failed": failed,
                "rows_imported": rows_imported, "errors": errors, **reconciliation}

    @staticmethod
    def _refresh_indexes(db: Session) -> dict[str, Any]:
        results: dict[str, Any] = {}
        try:
            from services.retrieval.enterprise_hybrid_rag_service import EnterpriseHybridRagService
            results["enterprise_rag"] = EnterpriseHybridRagService().rebuild(db)
        except Exception as exc: results["enterprise_rag"]={"status":"UNAVAILABLE","error":str(exc)}
        return results

    def recent_runs(self, db: Session, limit: int = 25) -> dict[str, Any]:
        rows=db.query(KnowledgeSyncRun).order_by(KnowledgeSyncRun.id.desc()).limit(max(1,min(limit,100))).all()
        return {"runs":[{"id":x.id,"source_id":x.source_id,"trigger":x.trigger,"status":x.status,
                         "discovered":x.discovered,"created":x.created_count,"updated":x.updated_count,
                         "skipped":x.skipped_count,"failed":x.failed_count,"started_at":x.started_at,"completed_at":x.completed_at}
                        for x in rows]}
