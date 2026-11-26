import unittest
from types import SimpleNamespace as Row
from services.agent.jira_search_routing import target, search_rows
class JiraSearchTests(unittest.TestCase):
    def test_intent(self):
        for q in ['give me jiras related to email','give me all jiras related to email','show Jira for email','list tickets mentioning email']:
            self.assertEqual(target(q),'email')
    def test_other_routes(self):
        for q in ['mapping related to email','test cases related to email','git commits related to email','code related to email','latest Jira for email','JIRAs related to email and mappings','Analyze CAS-2','complete impact of email']:
            self.assertIsNone(target(q))
    def test_scope(self):
        rows=[Row(jira_id='CAS-1',title='Email validation',requirement='',project_path='D:/app'),Row(jira_id='OTHER-1',title='Email',requirement='',project_path='D:/other'),Row(jira_id='CAS-2',title='emailing',requirement='',project_path='D:/app')]
        self.assertEqual([r['jira_id'] for r in search_rows(rows,'d:\\APP','email')],['CAS-1'])
        self.assertEqual(search_rows(rows,'','email'),[])
        self.assertEqual(search_rows(rows,'D:/app','countryCode'),[])
