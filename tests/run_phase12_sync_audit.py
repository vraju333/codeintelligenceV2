"""Phase 12B safe preflight: read-only live API + implementation inspection.
Does not register/sync/delete sources or modify the database.
"""
import argparse, json, re, time, urllib.request, urllib.parse
from pathlib import Path
from datetime import datetime, timezone

def fetch(base, path):
    start=time.perf_counter()
    try:
        with urllib.request.urlopen(base.rstrip('/')+path, timeout=25) as resp:
            data=json.loads(resp.read().decode('utf-8'))
            return {'ok':resp.status==200,'status':resp.status,'data':data,'elapsed_ms':round((time.perf_counter()-start)*1000)}
    except Exception as exc:
        return {'ok':False,'error':str(exc),'elapsed_ms':round((time.perf_counter()-start)*1000)}

def check(name, passed, details=None, kind='assertion'):
    return {'name':name,'passed':bool(passed),'kind':kind,'details':details}

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--base-url',default='http://127.0.0.1:8081')
    p.add_argument('--backend-root',default='.')
    p.add_argument('--project-path',required=True)
    p.add_argument('--output',default='phase12_sync_audit.json')
    args=p.parse_args()
    root=Path(args.backend_root)
    tests=[]
    status=fetch(args.base_url,'/api/knowledge-sync/status')
    tests.append(check('Backend status available',status['ok'],{k:v for k,v in status.items() if k!='data'}))
    sources=status.get('data',{}).get('sources',[]) if isinstance(status.get('data'),dict) else []
    tests.append(check('Sources response is a list',isinstance(sources,list),{'count':len(sources)}))
    tests.append(check('Unique source IDs',len([x.get('id') for x in sources])==len(set(x.get('id') for x in sources)),{'count':len(sources)}))
    norm=lambda x:str(x or '').replace('\\','/').rstrip('/').casefold()
    project_sources=[x for x in sources if norm(x.get('project_path'))==norm(args.project_path)]
    tests.append(check('Project source scope visible',True,{'count':len(project_sources)},'informational'))
    tests.append(check('Auto sync configuration visible',isinstance(status.get('data'),dict) and all(k in status['data'] for k in ('auto_sync_enabled','interval_seconds')),{'enabled':status.get('data',{}).get('auto_sync_enabled'),'interval_seconds':status.get('data',{}).get('interval_seconds')}))
    runs=fetch(args.base_url,'/api/knowledge-sync/runs?limit=10')
    tests.append(check('Sync run history available',runs['ok'],{k:v for k,v in runs.items() if k!='data'}))
    service=root/'services/knowledge/enterprise_knowledge_sync_service.py'
    scheduler=root/'services/knowledge/knowledge_sync_scheduler.py'
    router=root/'routers/knowledge_sync_router.py'
    tests.append(check('Sync implementation files present',all(f.is_file() for f in (service,scheduler,router)),{'missing':[str(f) for f in (service,scheduler,router) if not f.is_file()]}))
    if service.is_file():
        source=service.read_text(encoding='utf-8')
        tests.append(check('Hash checkpoint comparison implemented','cp.content_hash == digest' in source,kind='implementation-check'))
        tests.append(check('Project-scoped sync-all filtering implemented','project_path and' in source and 'source.project_path' in source,kind='implementation-check'))
        tests.append(check('Folder deletion reconciliation verified',False,'Not demonstrated by read-only inspection; requires isolated mutation test','requires-integration-test'))
    if scheduler.is_file():
        src=scheduler.read_text(encoding='utf-8')
        tests.append(check('Scheduler invokes scheduled sync','sync_all(db,trigger="SCHEDULED")' in src,kind='implementation-check'))
        tests.append(check('Scheduler actually executes at interval',False,'Requires timed isolated integration test','requires-integration-test'))
    for name in ('File addition and first import','Changed-file incremental update','Unchanged-file deduplication','Deletion/deactivation behavior','Cross-project isolation with mutations'):
        tests.append(check(name,False,'Not run: would modify persisted data','requires-integration-test'))
    assertions=[x for x in tests if x['kind']=='assertion']
    pending=[x['name'] for x in tests if x['kind']=='requires-integration-test']
    report={'suite':'phase12b_safe_sync_preflight','generated_at':datetime.now(timezone.utc).isoformat(),'base_url':args.base_url,'project_path':args.project_path,'passed':sum(x['passed'] for x in assertions),'total':len(assertions),'tests':tests,'pending_integration_tests':pending,'read_only':True,'phase12_complete':False}
    Path(args.output).write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(f"Preflight assertions: {report['passed']}/{report['total']}; pending integration checks: {len(pending)}")
    print('Report:',args.output)
    raise SystemExit(0 if report['passed']==report['total'] else 1)
if __name__=='__main__':main()
