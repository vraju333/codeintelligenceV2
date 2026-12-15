import tempfile
import unittest
from services.agent.historical_jira_evidence import collect
from services.agent.ask_intent_router import _classify_once

class Trace:
    def __init__(self, project): pass
    def analyse(self, key):
        return {'status':'MATCHED_COMMIT_MESSAGE','commits':[{'sha':key,'changed_files':['A.java'],'java_files':[]}]} if key != 'ABC-3' else {'status':'NO_EXPLICIT_COMMIT_LINK','commits':[]}

class HistoricalTests(unittest.TestCase):
    def test_compare(self):
        with tempfile.TemporaryDirectory() as p:
            r=collect('compare',p,['ABC-1','ABC-2'],compare=True,trace_factory=Trace)
            self.assertEqual(r['jira_comparison']['common_files'],['A.java'])
            self.assertFalse(r['execution_verified'])
    def test_partial(self):
        with tempfile.TemporaryDirectory() as p:
            r=collect('compare',p,['ABC-1','ABC-3'],compare=True,trace_factory=Trace)
            self.assertEqual(r['status'],'PARTIAL_MATCH')
            self.assertEqual(r['jira_comparison']['common_files'],[])
    def test_intent(self):
        self.assertEqual(_classify_once('Compare ABC-1 and ABC-2',lambda _: '{"intent":"JIRA_CODE_COMPARISON","symbol":null}').intent,'JIRA_CODE_COMPARISON')
    def test_no_project(self):
        self.assertEqual(collect('compare',None,['ABC-1'],trace_factory=Trace)['status'],'PROJECT_UNAVAILABLE')
