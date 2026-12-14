import json
from unittest.mock import Mock
from services.agent.ask_intent_router import classify
from services.agent.direct_repository_queries import answer
from test_direct_repository_queries import git

def test_paraphrases(tmp_path):
    git(tmp_path,'init'); git(tmp_path,'config','user.email','test@example.invalid'); git(tmp_path,'config','user.name','Test')
    (tmp_path/'Widget.java').write_text('class Widget {\n int count;\n void update() {\n count++;\n }\n}\n')
    git(tmp_path,'add','.'); git(tmp_path,'commit','-m','DEMO-123 update')
    for q in ('Git commits related to DEMO-123','Which commits addressed DEMO-123?','Show Git commits related to DEMO-123'):
        invoke=Mock(return_value=json.dumps(dict(intent='GIT_HISTORY',symbol='DEMO-123')))
        intent=classify(q,invoke)
        invoke.assert_called_once()
        assert intent.intent=='JIRA_GIT_HISTORY'
        assert len(answer(q,str(tmp_path),intent=intent)['git_commits'])==1
    q='Where does Widget use count?'
    intent=classify(q,lambda _:json.dumps(dict(intent='SOURCE_REFERENCES',symbol='count',owner='Widget')))
    assert answer(q,str(tmp_path),intent=intent)['affected_methods'][0]['method']=='update'

def test_file_and_invalid():
    import pytest
    intent=classify('Changes touching src/Widget.java',lambda _:json.dumps(dict(intent='FILE_HISTORY',symbol='src/Widget.java')))
    assert intent.symbol=='src/Widget.java'
    with pytest.raises(ValueError):
        classify('Git commits for DEMO-123',lambda _:json.dumps(dict(intent='JIRA_GIT_HISTORY',symbol='DEMO-456')))
