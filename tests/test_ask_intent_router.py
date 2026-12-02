import json
import unittest
from services.agent.ask_intent_router import classify

class IntentTests(unittest.TestCase):
    def test_variants(self):
        for q,i,s in [('give me all git commits for countryCode','GIT_HISTORY','countryCode'),('git commits for countryCode','GIT_HISTORY','countryCode'),('Find historical JIRAs related to logStartOffset in Kafka.','SYMBOL_JIRA_HISTORY','logStartOffset'),('Find historical JIRAs for FetchRequest.Builder.build page 2','SYMBOL_JIRA_HISTORY','FetchRequest.Builder.build'),('show all JIRAs in Kafka','JIRA_INVENTORY',None),('Explain CAS-2','OTHER',None)]:
            with self.subTest(q=q):
                result=classify(q,lambda _:json.dumps({'intent':i,'symbol':s}))
                self.assertEqual((result.intent,result.symbol),(i,s))
                self.assertEqual(result.page,2 if 'page 2' in q else 1)
    def test_invalid(self):
        for data in [{'intent':'DELETE','symbol':None},{'intent':'GIT_HISTORY','symbol':'invented'},{'intent':'JIRA_INVENTORY','symbol':'countryCode'}]:
            with self.assertRaises(ValueError): classify('git commits for countryCode',lambda _:json.dumps(data))
    def test_provider_failure(self):
        def fail(_): raise RuntimeError('offline')
        with self.assertRaises(RuntimeError): classify('git commits for countryCode',fail)

    def test_retry_and_recovery(self):
        from unittest.mock import Mock, patch
        q = "Explain the root cause of CAS-2, the implementation before and after the fix"
        with patch("services.agent.ask_intent_router.time.sleep"):
            invoke = Mock(side_effect=["invalid", '{"intent":"OTHER","symbol":null}'])
            self.assertEqual(classify(q, invoke).intent, "OTHER")
            self.assertEqual(invoke.call_count, 2)
            invoke = Mock(side_effect=RuntimeError("offline"))
            self.assertEqual(classify(q, invoke).intent, "OTHER")
            self.assertEqual(invoke.call_count, 2)
            with self.assertRaises(RuntimeError):
                classify("Find historical JIRAs for countryCode", invoke)
    def test_wrong_inventory(self):
        from unittest.mock import patch
        with patch("services.agent.ask_intent_router.time.sleep"):
            result = classify("Explain root cause of KAFKA-21410", lambda _: '{"intent":"JIRA_INVENTORY","symbol":null}')
            self.assertEqual(result.intent, "OTHER")
    def test_cache_scope(self):
        from unittest.mock import patch
        from services.agent.ask_intent_router import Intent, _cache
        _cache.clear()
        with patch("services.agent.ask_intent_router._classify_once", return_value=Intent("OTHER")) as mock:
            classify("Explain CAS-2", project_scope="a")
            classify("Explain CAS-2", project_scope="a")
            classify("Explain CAS-2", project_scope="b")
            self.assertEqual(mock.call_count, 2)
        _cache.clear()
