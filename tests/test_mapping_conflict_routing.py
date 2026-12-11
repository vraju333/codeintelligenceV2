import unittest
from services.agent.ask_mapping_documents_service import mapping_comparison_intent, mapping_document_intent, extract_attribute

class ConflictRoutingTests(unittest.TestCase):
    def test_conflict_variants(self):
        for q in ('Is there any conflict between the mapping documents and Java validation for countryCode?',
                  'Are mapping rules inconsistent with Java validation for accountType?',
                  'Show discrepancies between mapping and code for organizationCode'):
            with self.subTest(q=q):
                self.assertTrue(mapping_comparison_intent(q))
                self.assertFalse(mapping_document_intent(q))
                self.assertTrue(extract_attribute(q))
    def test_mapping_only(self):
        self.assertFalse(mapping_comparison_intent('Show mapping documents for countryCode'))
        self.assertTrue(mapping_document_intent('Show mapping documents for countryCode'))
    def test_code_only(self):
        self.assertFalse(mapping_comparison_intent('Show Java validation conflicts for countryCode'))
