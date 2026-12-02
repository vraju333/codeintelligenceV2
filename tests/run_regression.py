"""Read-only API regression checks. Python 3.9+, standard library only."""
import argparse, json, re, time, html, sys
from pathlib import Path
from datetime import datetime
from urllib.request import Request, urlopen
from urllib.error import HTTPError

P=argparse.ArgumentParser()
P.add_argument('--base-url',default='http://127.0.0.1:8081')
P.add_argument('--cas',default=r'D:\AIlearning\customer-account-service')
P.add_argument('--kafka',default=r'D:\AIlearning\kafka')
P.add_argument('--timeout',type=float,default=180)
P.add_argument('--cas-seconds',type=float,default=5)
P.add_argument('--kafka-seconds',type=float,default=15)
P.add_argument('--output',default='regression_reports')
args=P.parse_args()
OUT=Path(args.output)/datetime.now().strftime('%Y%m%d_%H%M%S_%f'); OUT.mkdir(parents=True)
results=[]
SHA='2facb6240988998efd0caa9b2efffd7c6f54522c'
FLUSH='18bc66cac9081b3916fa3dd76f69355835421c24'
TESTS=['testCommittedTombstoneAfterAbortedTransactionBeforeCleaningStart','testBuildOffsetMapSkipsAbortedTransactionSpanningCleaningStart','testCollectAbortedTransactionsFromStartOffset']
def flat(v): return json.dumps(v,ensure_ascii=False).lower()
def contains(v,*terms): return all(t.lower() in flat(v) for t in terms)
def evidence(d): return d.get('git_commit_evidence',{}) or d.get('git_commits',[])
def commits(d):
    def walk(v):
        if isinstance(v,dict):
            for k,x in v.items():
                if k in ('sha','commit_sha','hash','commit_hash') and isinstance(x,str): yield x.lower()
                else: yield from walk(x)
        elif isinstance(v,list):
            for x in v: yield from walk(x)
    return list(walk(evidence(d)))
def has_sha(d,s): return any(x.startswith(s) for x in commits(d))
def check(label,ok): return (label,bool(ok))
def ask(q): return ('ask',q)
def impact(mode,value): return ('impact',mode,value)
def run(name,project,request,validate):
    path=args.cas if project=='CAS' else args.kafka
    if request[0]=='ask': endpoint='/api/knowledge-agent/ask'; payload={'query':request[1],'project_path':path}
    else: endpoint='/api/requirement-impact/analyze'; payload={'mode':request[1],'value':request[2],'project':path}
    start=time.perf_counter(); d=None; checks=[]; error=None
    try:
        req=Request(args.base_url.rstrip('/')+endpoint,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'},method='POST')
        with urlopen(req,timeout=args.timeout) as r: d=json.load(r)
        elapsed=time.perf_counter()-start
        if not isinstance(d,dict): raise ValueError('Expected JSON object')
        checks=validate(d,elapsed)
        checks.insert(0,check('No explicit error status',str(d.get('status','')).upper() not in ('ERROR','FAILED','TIMEOUT','INDEX_MISSING','INDEX_NOT_READY','INTENT_UNAVAILABLE','CLARIFICATION_REQUIRED')))
    except Exception as e:
        elapsed=time.perf_counter()-start; error=str(e)
        if isinstance(e,HTTPError): error+=' '+e.read().decode(errors='replace')[:2000]
    status='ERROR' if error else 'PASS' if checks and all(ok for _,ok in checks) else 'FAIL'
    item={'name':name,'project':project,'status':status,'seconds':round(elapsed,3),'request':payload,'endpoint':endpoint,'checks':[{'name':n,'passed':ok} for n,ok in checks],'error':error}
    results.append(item); (OUT/(name+'.json')).write_text(json.dumps({'test':item,'response':d},indent=2,ensure_ascii=False),encoding='utf-8')
    print(f'{status:5} {name:28} {elapsed:.2f}s',flush=True)
    for n,ok in checks:
        if not ok: print('      FAIL: '+n,flush=True)
    if error: print('      '+error,flush=True)
    report()
def report():
    (OUT/'summary.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
    rows=''.join('<tr>'+''.join('<td>'+html.escape(str(x))+'</td>' for x in [r['name'],r['status'],r['seconds'],r['error'] or '; '.join(c['name'] for c in r['checks'] if not c['passed']) or 'All checks passed'])+'</tr>' for r in results)
    (OUT/'report.html').write_text('<!doctype html><meta charset="utf-8"><title>Regression report</title><style>body{font:16px system-ui;margin:32px}td,th{padding:10px;border-bottom:1px solid #ddd;text-align:left}</style><h1>CodeIntelligence regression</h1><p>'+html.escape(str({s:sum(r['status']==s for r in results) for s in ['PASS','FAIL','ERROR']}))+'</p><table><tr><th>Test</th><th>Status</th><th>Seconds</th><th>Details</th></tr>'+rows+'</table>',encoding='utf-8')
def cas_attr(d,t): return [check('FOUND',d.get('status')=='FOUND'),*[check(f'{k}: expected {n}',len(d.get(k) or [])==n) for k,n in [('affected_operations',6),('historical_jiras',6),('test_cases',10)]],check('Mapping evidence',bool(d.get('mappings'))),check('Regression recommendation',bool(d.get('regression_recommendations')))]
def diff(d): return [line for group in (d.get('git_commit_evidence') or {}).values() if isinstance(group,dict) for c in group.get('commits',[]) for f in c.get('java_files',[]) for line in f.get('diff_lines',[])]
def before_after(d,old,new):
    lines=diff(d); return [check('Removed implementation',any(str(x).startswith('-') and old.lower() in str(x).lower() for x in lines)),check('Added implementation',any(str(x).startswith('+') and new.lower() in str(x).lower() for x in lines))]
def isolation(d,prefix): return [check('Explicit empty result',str(d.get('status','')).upper() in ('NO_MATCH','NO_EVIDENCE_FOUND','NOT_FOUND','NO_RESULTS') or (d.get('source') in ('SYMBOL_JIRA_HISTORY','GIT_SYMBOL_HISTORY') and not d.get('jiras') and not evidence(d))),check('No foreign JIRA evidence',not re.search(r'\b'+prefix+r'-\d+\b',flat([d.get('jiras'),evidence(d),d.get('historical_jiras')]),re.I)),check('No commits',not commits(d))]
CASQ='Explain the root cause of CAS-2, the implementation before and after the fix, and why the code changed.'
KQ='Explain the root cause of KAFKA-21410, the implementation before and after the fix, and why the code changed.'
FQ='Find historical JIRAs related to the flushPath method in Kafka. Include Git commits and historical code changes.'
run('01_cas_attribute','CAS',impact('attribute','countryCode'),cas_attr)
run('02_cas_jira','CAS',impact('jira','CAS-2'),lambda d,t:[check('FOUND',d.get('status')=='FOUND'),check('CAS-2 record',contains(d.get('jira'),'CAS-2')),check('Verified change commit',contains(d.get('verified_code_changes'),'bf2e00c'))])
run('03_cas_git','CAS',ask('git commits related to countryCode'),lambda d,t:[check('CAS-2 commit',has_sha(d,'bf2e00c')),check('Initial commit',has_sha(d,'42cfaf5'))])
run('04_cas_root_cause','CAS',ask(CASQ),lambda d,t:[check('Commit evidence',has_sha(d,'bf2e00c')),check('Validation rationale terms',contains(d.get('answer'),'country','two'))])
run('05_cas_before_after','CAS',ask(CASQ),lambda d,t:[check('CAS-2 commit',has_sha(d,'bf2e00c'))]+before_after(d,'country','country'))
run('06_cas_regression','CAS',impact('jira','CAS-2'),lambda d,t:[check('Imported tests',bool(d.get('test_cases'))),check('Recommendations',bool(d.get('regression_recommendations'))),check('Country validation evidence',contains(d.get('test_cases'),'country'))])
run('07_cas_isolation','CAS',ask('Find historical JIRAs associated with the collectAbortedTransactions method.'),lambda d,t:isolation(d,'KAFKA'))
run('08_cas_latency','CAS',impact('attribute','countryCode'),lambda d,t:cas_attr(d,t)+[check(f'Latency <= {args.cas_seconds}s',t<=args.cas_seconds)])
run('09_kafka_attribute','Kafka',ask('Find historical JIRAs related to the logStartOffset attribute in Kafka. Identify affected classes, methods and Git commits.'),lambda d,t:[check('KAFKA-21410 in JIRA records',contains(d.get('jiras'),'KAFKA-21410')),check('Expected commit',has_sha(d,SHA))])
run('10_kafka_jira','Kafka',impact('jira','KAFKA-21075'),lambda d,t:[check('FOUND',d.get('status')=='FOUND'),check('JIRA record',contains(d.get('jira'),'KAFKA-21075')),check('Verified change commit',contains(d.get('verified_code_changes'),FLUSH))])
run('11_kafka_git','Kafka',ask(FQ),lambda d,t:[check('Expected commit',has_sha(d,FLUSH)),check('KAFKA-21075',contains(d.get('jiras'),'KAFKA-21075'))])
run('12_kafka_root_cause','Kafka',ask(KQ),lambda d,t:[check('Expected commit',has_sha(d,SHA)),check('Root cause terms',contains(d.get('answer'),'aborted','tombstone','offset'))])
run('13_kafka_before_after','Kafka',ask(KQ),lambda d,t:[check('Expected commit',has_sha(d,SHA))]+before_after(d,'long logStartOffset, long baseOffset','long startOffset, long upperBoundOffset'))
run('14_kafka_regression','Kafka',impact('jira','KAFKA-21410'),lambda d,t:[check('Historical test candidate '+x,contains(d.get('regression_recommendations'),x)) for x in TESTS])
run('15_kafka_isolation','Kafka',ask('Find historical JIRAs associated with the nonexistentKafkaAttributeXYZ attribute in Kafka.'),lambda d,t:isolation(d,'CAS'))
run('16_kafka_latency','Kafka',ask(FQ),lambda d,t:[check('Expected commit',has_sha(d,FLUSH)),check(f'Latency <= {args.kafka_seconds}s',t<=args.kafka_seconds)])
print('\nReport:',OUT.resolve()); sys.exit(0 if all(r['status']=='PASS' for r in results) else 1)
