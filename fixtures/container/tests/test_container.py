import os
import unittest


class ContainerSmoke(unittest.TestCase):
    def test_inside_container(self):
        reports = os.environ['CI_TEST_RESULTS_DIR']
        self.assertEqual(reports, '/tmp/ci-runner-reports')
        self.assertTrue(os.path.isdir(reports))
        self.assertTrue(os.access(reports, os.W_OK))

    def test_checkout_writable(self):
        self.assertTrue(os.access('.', os.W_OK))
