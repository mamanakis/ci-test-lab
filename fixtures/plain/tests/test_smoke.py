import os
import unittest


class Smoke(unittest.TestCase):
    def test_env(self):
        self.assertEqual(os.environ.get('CI'), 'true')
        self.assertTrue(os.environ.get('CI_TEST_RESULTS_DIR'))

    def test_math(self):
        self.assertEqual(2 + 2, 4)
