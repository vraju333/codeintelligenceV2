import tempfile
import unittest
from services.agent.historical_jira_evidence import collect
from services.agent.jira_commit_trace_service import JiraCommitTraceService

class Trace:
    def __init__(self, project): pass
    def analyse(self, key):
        return {'status':'MATCHED_COMMIT_MESSAGE','commits':[
            {'sha':'a','java_files':[{'file':'src/test/A.java','is_test':True,'changed_methods':[{'method':'actual','change':'ADDED','is_test_method':True},{'method':'helper','is_test_method':False}]},{'file':'src/test/B.scala','is_test':True,'method_resolution':'FILE_ONLY'}]},
            {'sha':'b','java_files':[]}]}

class RegressionEvidenceTests(unittest.TestCase):
    def test_annotations(self):
        for name in ('Test','ParameterizedTest','RepeatedTest'):
            self.assertTrue(JiraCommitTraceService.is_test_method('@'+name+'\nvoid example() {}'))
        self.assertFalse(JiraCommitTraceService.is_test_method('@AfterEach\nvoid teardown() {}'))
        self.assertFalse(JiraCommitTraceService.is_test_method('void testHelper() {}'))
    def test_paths(self):
        self.assertTrue(JiraCommitTraceService.is_test_file('module/src/test/scala/A.scala'))
        self.assertFalse(JiraCommitTraceService.is_test_file('module/src/main/java/A.java'))
    def test_comparison(self):
        with tempfile.TemporaryDirectory() as p:
            r=collect('compare',p,['ABC-1','ABC-2'],compare=True,tests_only=True,trace_factory=Trace)
        self.assertEqual(r['jira_comparison']['common_files'],['src/test/A.java','src/test/B.scala'])
        self.assertEqual(len(r['git_commits']),2)
        f=r['historical_test_changes']['ABC-1'][0]
        self.assertEqual(f['changed_methods'][0]['method'],'actual')
        self.assertEqual(f['other_changed_methods'][0]['method'],'helper')
        self.assertFalse(r['execution_verified'])
