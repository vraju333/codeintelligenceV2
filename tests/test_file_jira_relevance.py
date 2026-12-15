import re
import sys
import types
import unittest
from unittest.mock import patch
from services.agent.file_jira_relevance import explicit_java_files, filter_file_history

class FileJiraRelevanceTests(unittest.TestCase):
    def test_filter(self):
        gate = types.SimpleNamespace(JIRA_KEY=re.compile(r'\b[A-Z][A-Z0-9_]+-\d+\b', re.I))
        rows = [{'sha':'a','subject':'APP-1 old','committed_at':'2025-01-01T00:00:00Z'}, {'sha':'b','subject':'APP-2 new','committed_at':'2026-01-01T00:00:00Z'}, {'sha':'c','subject':'no ticket'}, {'sha':'d','subject':'APP-1 again'}]
        with patch.dict(sys.modules, {'services.agent.ask_workspace_gate':gate}):
            result = filter_file_history({'status':'FOUND','git_commits':rows})
            self.assertEqual([r['jira_id'] for r in result['jiras']], ['APP-2','APP-1'])
            self.assertEqual(len(result['git_commits']),3)
            self.assertEqual(len(result['git_commit_evidence']['APP-1']['commits']),2)
            self.assertEqual(filter_file_history({'status':'FOUND','git_commits':[rows[2]]})['status'],'NOT_FOUND')
    def test_entity(self):
        self.assertEqual(explicit_java_files('Which JIRAs modified src/Example.java?'), ['src/Example.java'])
        self.assertEqual(explicit_java_files('List all JIRAs'), [])
    def test_error(self):
        self.assertEqual(filter_file_history({'status':'AMBIGUOUS'})['status'],'AMBIGUOUS')
