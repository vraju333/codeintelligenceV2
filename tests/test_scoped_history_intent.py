import unittest
from services.agent.ask_intent_router import _classify_once

class ScopedHistoryTests(unittest.TestCase):
    def test_separate_owner(self):
        result = _classify_once('How has amount in Ledger changed historically?', lambda _: '{"intent":"GIT_HISTORY","symbol":"amount","owner":"Ledger"}')
        self.assertEqual((result.symbol, result.owner), ('amount','Ledger'))
    def test_qualified_output(self):
        result = _classify_once('How has amount in Ledger changed historically?', lambda _: '{"intent":"GIT_HISTORY","symbol":"Ledger.amount"}')
        self.assertEqual((result.symbol, result.owner), ('amount','Ledger'))
    def test_unverified_owner(self):
        with self.assertRaises(ValueError):
            _classify_once('History of amount', lambda _: '{"intent":"GIT_HISTORY","symbol":"amount","owner":"Ledger"}')
    def test_unscoped(self):
        self.assertIsNone(_classify_once('commits of amount', lambda _: '{"intent":"GIT_HISTORY","symbol":"amount"}').owner)
