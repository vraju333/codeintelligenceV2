import subprocess
from services.agent.direct_repository_queries import answer

def git(root,*args):
    subprocess.run(['git','-C',str(root),*args],check=True,capture_output=True)

def test_repository_queries(tmp_path):
    git(tmp_path,'init'); git(tmp_path,'config','user.email','test@example.invalid'); git(tmp_path,'config','user.name','Test')
    (tmp_path/'Widget.java').write_text('class Widget {\n int count;\n void update() {\n count++;\n // count\n String s = "count";\n }\n}\n')
    (tmp_path/'Other.java').write_text('class Other {\n void run() {\n int count = 2;\n }\n}\n')
    git(tmp_path,'add','.'); git(tmp_path,'commit','-m','DEMO-123 update'); git(tmp_path,'commit','--allow-empty','-m','DEMO-1234 unrelated')
    r=answer('Which methods reference count in Widget?',str(tmp_path))
    assert r['status']=='PARTIAL_SOURCE_EVIDENCE'
    assert [(x['method'],x['line']) for x in r['affected_methods']]==[('update',4)]
    assert answer('What is the impact of changing count?',str(tmp_path))['source_reference_count']==3
    assert answer('Which methods reference absent?',str(tmp_path))['status']=='NOT_FOUND'
    assert len(answer('Show Git commits related to DEMO-123',str(tmp_path))['git_commits'])==1
    assert answer('Show JIRA details for DEMO-123',str(tmp_path)) is None

def test_production_priority_and_ambiguity(tmp_path):
    git(tmp_path,'init')
    for name in ('A/src/test/java/NoiseTest.java','Z/src/main/java/Alpha.java','Z/src/main/java/Beta.java'):
        p=tmp_path/name; p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text('class '+p.stem+' {\n void run() {\n'+' value++;\n'* (200 if 'test' in name else 1)+' }\n}\n')
    git(tmp_path,'add','.')
    r=answer('What is the impact of changing value?',str(tmp_path))
    assert r['source_reference_count']==202
    assert r['reference_counts']=={'SOURCE':2,'TEST':200,'BENCHMARK':0}
    assert r['scope_ambiguous'] and r['truncated'] and not r['impact_verified']
    assert [x['class_name'] for x in r['affected_methods'][:2]]==['Alpha','Beta']
    assert len(r['affected_methods'])==32
