import tempfile
import unittest
from pathlib import Path
from services.agent.large_repo_attribute_impact import answer


class LargeAttributeTests(unittest.TestCase):
    def test_attribute_and_test_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main = root / 'spring-beans/src/main/java/demo'
            test = root / 'spring-beans/src/test/java/demo'
            main.mkdir(parents=True)
            test.mkdir(parents=True)
            (main / 'Bean.java').write_text('class Bean { void update() { String beanName = "x"; } }')
            (test / 'BeanTest.java').write_text('class BeanTest { void test() { String beanName = "y"; } }')
            (main / 'Other.java').write_text('class Other {}')
            result = answer('Analyze the impact of beanName in Spring Framework', str(root), threshold=1)
            self.assertEqual(result['source_reference_count'], 2)
            self.assertEqual(len(result['related_test_candidates']), 1)
            self.assertFalse(result['cross_method_dataflow_verified'])
            self.assertIsNone(answer('Show Jira for beanName', str(root), threshold=1))

if __name__ == '__main__':
    unittest.main()
