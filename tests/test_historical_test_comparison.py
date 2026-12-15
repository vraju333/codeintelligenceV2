import tempfile
import unittest
from services.agent.historical_jira_evidence import collect
class Trace:
    def __init__(self, project): pass
    def analyse(self,key):
        return {'status':'FOUND','commits':[{'sha':key,'changed_files':['App.java','Test.java'], 'java_files':[{'file':'App.java','is_test':False},{'file':'Test.java','is_test':True}]}]}
class TestComparison(unittest.TestCase):
    def test_scope(self):
        with tempfile.TemporaryDirectory() as p:
            r=collect('compare',p,['ABC-1','ABC-2'],compare=True,tests_only=True,trace_factory=Trace)
            self.assertEqual(r['jira_comparison']['common_files'],['Test.java'])
            self.assertEqual(len(r['git_commit_evidence']),2)
            self.assertNotIn('App.java',r['answer'])
            self.assertFalse(r['execution_verified'])
    def test_code_unchanged(self):
        with tempfile.TemporaryDirectory() as p:
            r=collect('compare',p,['ABC-1','ABC-2'],compare=True,trace_factory=Trace)
            self.assertEqual(r['jira_comparison']['common_files'],['App.java','Test.java'])
