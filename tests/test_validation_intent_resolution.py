import json
import unittest
from unittest.mock import patch
from services.agent.ask_intent_router import classify

class ValidationIntentTests(unittest.TestCase):
    def test_field_variants(self):
        for field in ('country code', 'country_code', 'countryCode', 'CountryCode'):
            with self.subTest(field=field):
                result = classify('How many characters does the country code accept now?', lambda _: json.dumps(dict(intent='CURRENT_VALIDATION', symbol=field)))
                self.assertEqual((result.intent,result.symbol), ('CURRENT_VALIDATION','countryCode'))
    def test_generic_field(self):
        result = classify('What length does branch reference accept?', lambda _: '{"intent":"CURRENT_VALIDATION","symbol":"branch reference"}')
        self.assertEqual(result.symbol,'branchReference')
    def test_unrelated_field_rejected(self):
        with patch('services.agent.ask_intent_router.time.sleep'):
            with self.assertRaises(ValueError):
                classify('How many characters does the country code accept now?', lambda _: '{"intent":"CURRENT_VALIDATION","symbol":"customerEmail"}')
    def test_history_preserved(self):
        result = classify('When did countryCode start accepting exactly three letters?', lambda _: '{"intent":"VALIDATION_HISTORY","symbol":"countryCode","after":3}')
        self.assertEqual((result.symbol,result.after),('countryCode',3))
