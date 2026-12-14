from types import SimpleNamespace
from services.agent.jira_evidence_links import resolve_links
from services.agent.graph_question_service import ticket_graph

def test_links_scope():
    row = SimpleNamespace(project_path='repo', source_type='JIRA', enabled='true', config_json='{"project_key":"ABC"}', location='https://jira.example.org')
    assert resolve_links({'jira':'ABC-1'}, [row], 'repo') == {'ABC-1':'https://jira.example.org/browse/ABC-1'}
    assert resolve_links({'jira':'ABC-1'}, [row], 'other') == {}
    row.enabled = 'false'
    assert resolve_links({'jira':'ABC-1'}, [row], 'repo') == {}

def test_graph_history():
    graph = ticket_graph('ABC-1', {'commits':[{'sha':'abc', 'java_files':[{'file':'src/Example.java','changed_methods':[{'method':'run'}]}]}]})
    assert len(graph['nodes']) == 4 and len(graph['edges']) == 3
    assert all('VERIFIED' not in e['status'] for e in graph['edges'])
    assert not ticket_graph('ABC-1', {})['edges']
