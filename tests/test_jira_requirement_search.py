import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace, ModuleType
import sys
from services.agent.jira_requirement_search import rank, search
from services.agent.ask_accuracy_guard import _jira_attribute

class RequirementSearchTests(unittest.TestCase):
    def test_exact_title_ranking(self):
        rows=[dict(summary='Automatic renewal of expired customer subscriptions', jira_id='A-1'),dict(summary='Automatic renewal of expired customer accounts',jira_id='A-2')]
        self.assertEqual(rank(rows[0]['summary'],rows)[0]['jira_id'],'A-1')

    def test_existing_route_preserves_phrase(self):
        phrase='atomic commit of source connector records and offsets'
        with patch.dict(sys.modules, {'db_models':SimpleNamespace(JiraKnowledge=object()), 'services.agent.ask_mapping_documents_service':SimpleNamespace(extract_attribute=lambda q:'atomic')}):
            with patch('services.agent.jira_requirement_search.search',return_value={'status':'FOUND'}) as lookup:
                _jira_attribute(None,'JIRA related to '+phrase,'repo')
                lookup.assert_called_once_with(None,'JIRA related to '+phrase,'repo',phrase)

    def test_live_exact_match_and_scope(self):
        phrase='automatic renewal of expired customer subscriptions'
        issue_model, source_model=object(),object()
        source=SimpleNamespace(project_path='repo',enabled='true',config_json='{"project_key":"ABC","anonymous":true,"api_version":2}',location='https://jira.example.org',id=1)
        foreign=SimpleNamespace(**{**vars(source),'project_path':'other'})
        local=SimpleNamespace(project_path='repo',jira_id='ABC-2',title='Automatic renewal of expired customer accounts',requirement='')
        db=Mock(); db.query.side_effect=lambda model: SimpleNamespace(all=lambda:[local]) if model is issue_model else SimpleNamespace(filter_by=lambda **kw:SimpleNamespace(all=lambda:[foreign,source]))
        connector=Mock(); connector._jira_request.return_value={'issues':[{'key':'ABC-1','fields':{'summary':phrase}},{'key':'XYZ-1','fields':{'summary':phrase}}]}
        modules={'db_models':SimpleNamespace(JiraKnowledge=issue_model,KnowledgeSyncSource=source_model),'config':SimpleNamespace(settings=SimpleNamespace(JIRA_LIVE_ENABLED=True,JIRA_BASE_URL='')),'services.agent.ask_workspace_gate':SimpleNamespace(canonical=lambda x:x),'services.knowledge.enterprise_knowledge_sync_service':SimpleNamespace(EnterpriseKnowledgeSyncService=lambda:connector)}
        with patch.dict(sys.modules,modules):
            result=search(db,'JIRA related to '+phrase,'repo','JIRA related to '+phrase)
        self.assertEqual(result['candidate_jiras'],['ABC-1'])
        self.assertEqual(result['jira_matches'][0]['evidence_source'],'LIVE_JIRA')
        self.assertEqual(connector._jira_request.call_count,1)
        self.assertIn('project = ABC',connector._jira_request.call_args.args[1]['jql'])
        self.assertIn(phrase,connector._jira_request.call_args.args[1]['jql'])
        self.assertNotIn('jira related to',connector._jira_request.call_args.args[1]['jql'])

if __name__=='__main__': unittest.main()
