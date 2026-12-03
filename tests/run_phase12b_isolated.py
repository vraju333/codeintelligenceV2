"""Phase 12B isolated document-folder integration checks. No production DB or APIs used."""
import argparse, json, sys, tempfile, traceback
from pathlib import Path
from datetime import datetime, timezone


def run():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from db_models import KnowledgeDocument, KnowledgeSyncSource, KnowledgeSyncItem, KnowledgeSyncRun
    from services.knowledge.enterprise_knowledge_sync_service import EnterpriseKnowledgeSyncService
    results=[]
    def check(name, ok, details=None):
        results.append({'name':name,'passed':bool(ok),'details':details})
    with tempfile.TemporaryDirectory(prefix='ci_phase12b_') as root:
        root=Path(root)
        engine=create_engine('sqlite:///'+str(root/'isolated.sqlite'),connect_args={'check_same_thread':False})
        Base.metadata.create_all(engine)
        Session=sessionmaker(bind=engine)
        db=Session()
        service=EnterpriseKnowledgeSyncService()
        # Replace ingestion with a local DB-only stand-in. No vector database, external LLM, JIRA or prod writes.
        def isolated_ingest(session, *, source_type, title, content, source_ref, project_path, metadata=None, **kwargs):
            doc=KnowledgeDocument(source_type=source_type,title=title,content=content,source_ref=source_ref,
                                  project_path=project_path,status='ACTIVE',metadata_json=json.dumps(metadata or {}))
            session.add(doc);session.flush()
            return {'document':{'id':doc.id}}
        service.knowledge.ingest=isolated_ingest
        service._refresh_indexes=lambda session: {'status':'SKIPPED_ISOLATED'}
        service.extractor.SUPPORTED_EXTENSIONS={'.txt'}
        service.extractor.extract=lambda filename,data: data.decode('utf-8')
        a=root/'a'; b=root/'b';a.mkdir();b.mkdir()
        project_a=str(root/'projectA');project_b=str(root/'projectB')
        s1=service.register(db,name='phase12-A',source_type='DOCUMENT_FOLDER',location=str(a),project_path=project_a)['source']['id']
        s2=service.register(db,name='phase12-B',source_type='DOCUMENT_FOLDER',location=str(b),project_path=project_b)['source']['id']
        file=a/'example.txt';file.write_text('first revision',encoding='utf-8')
        first=service.sync_source(db,s1,rebuild_indexes=False)
        check('First import',first.get('created')==1 and first.get('failed')==0,first)
        again=service.sync_source(db,s1,rebuild_indexes=False)
        check('Unchanged dedup',again.get('skipped')==1 and again.get('created')==0,again)
        file.write_text('second revision',encoding='utf-8')
        changed=service.sync_source(db,s1,rebuild_indexes=False)
        docs=db.query(KnowledgeDocument).filter_by(project_path=project_a).all()
        check('Changed-file update',changed.get('updated')==1 and sum(d.status=='ACTIVE' for d in docs)==1 and sum(d.status=='SUPERSEDED' for d in docs)==1,changed)
        other=b/'other.txt';other.write_text('project B',encoding='utf-8')
        scoped=service.sync_all(db,project_path=project_b)
        check('Project-scoped sync-all',len(scoped.get('sources',[]))==1 and scoped['sources'][0].get('source_id')==s2,scoped)
        check('Project B evidence isolation',db.query(KnowledgeDocument).filter_by(project_path=project_b,status='ACTIVE').count()==1 and db.query(KnowledgeDocument).filter_by(project_path=project_a,status='ACTIVE').count()==1)
        file.unlink()
        deleted=service.sync_source(db,s1,rebuild_indexes=False)
        cp=db.query(KnowledgeSyncItem).filter_by(source_id=s1).first()
        active=db.query(KnowledgeDocument).filter_by(project_path=project_a,status='ACTIVE').count()
        check('Deleted-file reconciliation',active==0 and cp is not None and cp.status!='ACTIVE',{'sync':deleted,'active_documents':active,'checkpoint_status':cp.status if cp else None})
        runs=db.query(KnowledgeSyncRun).filter_by(source_id=s1).count()
        check('Audit history',runs>=4,{'run_count':runs})
        # Scheduler presence is not a timing test: real interval requires separate isolated process.
        check('Scheduled run execution',False,{'status':'NOT_TESTED','reason':'Requires separate isolated scheduler process and interval observation'})
        db.close();engine.dispose()
    return results

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',default='phase12b_isolated_results.json');args=p.parse_args()
    try:
        results=run();error=None
    except Exception as exc:
        results=[];error={'message':str(exc),'traceback':traceback.format_exc()}
    report={'suite':'phase12b_isolated_document_sync','generated_at':datetime.now(timezone.utc).isoformat(),
            'passed':sum(r['passed'] for r in results),'total':len(results),'results':results,
            'error':error,'isolation':'Temporary SQLite DB and temporary folders; ingestion stubbed; no external service calls',
            'limitations':['JIRA, Excel mapping and test-suite ingestion not exercised','Scheduler interval execution not exercised','Stubbed ingestion validates sync orchestration, not actual search index rebuilding']}
    Path(args.output).write_text(json.dumps(report,indent=2,default=str),encoding='utf-8')
    print(f"Phase 12B: {report['passed']}/{report['total']} passed; output={args.output}")
    if error: print(error['message'],file=sys.stderr)
    sys.exit(1 if error or report['passed']!=report['total'] else 0)
