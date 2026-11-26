import unittest
from services.agent.attribute_evidence_lookup import parse
from services.agent.ask_mapping_documents_service import extract_attribute
class LookupTests(unittest.TestCase):
    def test_screenshots(self):
        for q, expected in [('give me jiras ,mappings related to countryCode',(['JIRA','MAPPINGS'],'countryCode')),('give me mapping documents related to email',(['MAPPINGS'],'email')),('give me mapping jira and test documents related to countrycode',(['MAPPINGS','JIRA','TESTS'],'countrycode')),('give me jira related to countryCode',(['JIRA'],'countryCode')),('give me jiras related to email',(['JIRA'],'email'))]:
            self.assertEqual(parse(q),expected)
    def test_other_routes(self):
        for q in ['Trace AbstractBeanFactory.doGetBean() execution flow','give me latest jira for email','compare mapping and code for email','give me jira CAS-2','complete impact of email']:
            self.assertIsNone(parse(q))
    def test_mapping_email(self):
        self.assertEqual(extract_attribute('give me mapping documents related to email'),'email')
if __name__=='__main__': unittest.main()
