import unittest
from unittest.mock import Mock
from services.agent.ask_intent_router import classify, explicit_history

class HistoryIntentTests(unittest.TestCase):
    def test_explicit_queries(self):
        invoke = Mock(side_effect=RuntimeError('offline'))
        for query, intent, page in [
            ('Find historical changes to the logStartOffset attribute, excluding test-only references.', 'SYMBOL_JIRA_HISTORY', 1),
            ('Find all historical Git commits related to logStartOffset page 2.', 'GIT_HISTORY', 2),
            ('Find historical JIRAs related to FetchRequest.Builder.build.', 'SYMBOL_JIRA_HISTORY', 1),
        ]:
            result = classify(query, invoke)
            self.assertEqual((result.intent, result.page), (intent, page))
            self.assertEqual(result.symbol, 'FetchRequest.Builder.build' if 'Builder' in query else 'logStartOffset')
        invoke.assert_not_called()

    def test_no_broad_match(self):
        for query in ['Find all historical Git commits related to logStartOffset and compare mappings', 'Find historical JIRAs related to CAS-2', 'Find historical JIRAs related to x; delete data', 'Find historical JIRAs related to']:
            self.assertIsNone(explicit_history(query))
