"""Consolidated product regression; no application source changes."""
import argparse, json, subprocess, sys, tempfile
from pathlib import Path
from run_repository_validation import request

CASES = [
 ('give me jiras related to email','email',['JIRA']),
 ('give me mapping documents related to email','email',['MAPPINGS']),
 ('give me jiras ,mappings related to countryCode','countryCode',['JIRA','MAPPINGS']),
 ('give me mapping jira and test documents related to countrycode','countrycode',['MAPPINGS','JIRA','TESTS']),
 ('give me jira related to countryCode','countryCode',['JIRA']),
 ('give me test cases related to countryCode','countryCode',['TESTS']),
 ('give me jiras related to zzUnknownFieldX927','zzUnknownFieldX927',['JIRA'])]
KEYS={'JIRA':('jira_matches','jiras','candidate_jiras'),'MAPPINGS':('mapping_rows','mapping_documents'),'TESTS':('test_suites',)}
def scope(s): return str(s or '').replace('\\','/').rstrip('/').casefold()
def validate(data, field, kinds, project, expected):
    errors=[]; review=[]
    if not isinstance(data,dict): return ['response is not an object'],review
    for key,value in [('source','ATTRIBUTE_EVIDENCE_LOOKUP'),('requested_sources',kinds)]:
        if data.get(key)!=value: errors.append(key+' mismatch')
    if scope(data.get('project_path'))!=scope(project): errors.append('project mismatch')
    if str(data.get('attribute','')).casefold()!=field.casefold(): errors.append('attribute mismatch')
    if data.get('presentation_plan',{}).get('primary_sections')!=kinds: errors.append('presentation mismatch')
    states=data.get('source_status',{})
    if set(states)!=set(kinds): errors.append('source status mismatch')
    for kind,keys in KEYS.items():
        if kind not in kinds:
            if any(data.get(k) for k in keys): errors.append('unexpected '+kind+' evidence')
            continue
        state=states.get(kind)
        if state not in ('FOUND','NOT_FOUND'): errors.append(kind+' retrieval error')
        if expected and state!='FOUND': errors.append(kind+' expected positive evidence')
        if field.startswith('zzUnknown') and state!='NOT_FOUND': errors.append('unknown field returned evidence')
        rows=data.get(keys[0],[])
        if kind=='TESTS': rows=rows.get('test_cases',[]) if isinstance(rows,dict) else []
        if state=='FOUND' and not rows: errors.append(kind+' FOUND without rows')
        if state=='NOT_FOUND' and rows: errors.append(kind+' NOT_FOUND with rows')
        for row in rows:
            if isinstance(row,dict) and row.get('project_path') and scope(row['project_path'])!=scope(project): errors.append(kind+' foreign project row')
        if state=='FOUND': review.append(kind+' exact expected IDs and relevance require fixture or manual review')
    return errors,review

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--project',required=True); p.add_argument('--java-project',required=True); p.add_argument('--base-url',default='http://127.0.0.1:8081'); p.add_argument('--output',default='product_regression.json'); p.add_argument('--timeout',type=int,default=120); a=p.parse_args()
    results=[]; report={'results':results,'limitations':['Live frontend not tested','Positive evidence identity and completeness require review','Existing unit tests may require configured dependencies and test database; run in development only','Repository runner changes active project; original selection restored to --project','No indexing requested']}
    def save():
        report['counts']={s:sum(r['status']==s for r in results) for s in ('PASS','FAIL','MANUAL_REVIEW','BLOCKED')}; Path(a.output).write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')
    def add(name,status,**kw): results.append(dict(name=name,status=status,**kw)); save(); print(status,name,flush=True)
    root=Path(__file__).resolve().parent.parent
    if not Path(a.project).is_dir() or not Path(a.java_project).is_dir(): add('repository paths','BLOCKED'); return 2
    selection=request(a.base_url,'/api/projects/select',{'project_path':a.project},a.timeout)
    if not selection['ok']: add('project selection','BLOCKED',response=selection); return 2
    try:
        for query,field,kinds in CASES:
            r=request(a.base_url,'/api/knowledge-agent/ask',{'query':query,'project_path':a.project},a.timeout)
            errors,review=validate(r.get('data'),field,kinds,a.project,not field.startswith('zzUnknown')) if r['ok'] else (['HTTP failure'],[])
            add(query,'FAIL' if errors else 'PASS',errors=errors,response=r)
            if review: add(query+' evidence relevance','MANUAL_REVIEW',notes=review)
        # Run existing unit tests in their original environment, preserving output.
        try:
            proc=subprocess.run([sys.executable,'-m','pytest','tests','-q'],cwd=root,capture_output=True,text=True,errors='replace',timeout=900)
            add('existing unit suite','PASS' if proc.returncode==0 else 'BLOCKED' if proc.returncode in (2,3,4,5) or 'No module named pytest' in proc.stderr else 'FAIL',exit_code=proc.returncode,stdout=proc.stdout,stderr=proc.stderr)
        except subprocess.TimeoutExpired: add('existing unit suite','BLOCKED',reason='900 second timeout')
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/'repository.json'
            proc=subprocess.run([sys.executable,str(root/'tests/run_repository_validation.py'),'--java-project',a.java_project,'--base-url',a.base_url,'--timeout',str(a.timeout),'--output',str(out)],cwd=root)
            if out.exists():
                sub=json.loads(out.read_text(encoding='utf-8')); report['repository_report']=sub
                add('large Java repository','FAIL' if proc.returncode or sub.get('failed') else 'PASS',exit_code=proc.returncode)
                if sub.get('manual_review'): add('repository semantic accuracy','MANUAL_REVIEW',count=sub['manual_review'])
            else: add('large Java repository','BLOCKED',exit_code=proc.returncode)
    finally:
        r=request(a.base_url,'/api/projects/select',{'project_path':a.project},a.timeout); add('restore project','PASS' if r['ok'] else 'FAIL',response=r)
    return 1 if report['counts']['FAIL'] or report['counts']['BLOCKED'] else 0
if __name__=='__main__': sys.exit(main())
