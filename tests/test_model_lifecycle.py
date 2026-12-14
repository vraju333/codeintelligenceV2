import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace
from services.agent import ask_intent_router as router
from services.retrieval import shared_embeddings as embeddings

class ModelLifecycleTests(unittest.TestCase):
    def test_production_no_retry(self):
        with patch.object(router, '_bounded_classify', side_effect=TimeoutError) as call:
            with self.assertRaises(TimeoutError):
                router.classify('Which methods reference exampleField?')
            self.assertEqual(call.call_count, 1)

    def test_busy_provider(self):
        with patch.object(router, '_intent_slots') as slots:
            slots.acquire.return_value = False
            with self.assertRaises(TimeoutError):
                router._bounded_classify('example')

    def test_shared_model(self):
        factory = Mock(return_value=object())
        with patch.object(embeddings, '_model', None), patch.dict('sys.modules', {'langchain_huggingface': SimpleNamespace(HuggingFaceEmbeddings=factory)}):
            self.assertIs(embeddings.shared_embeddings(), embeddings.shared_embeddings())
            factory.assert_called_once()
