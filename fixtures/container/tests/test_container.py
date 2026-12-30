import os
import tempfile
import unittest


class ContainerSmoke(unittest.TestCase):
    def test_inside_container(self):
        reports = os.environ['CI_TEST_RESULTS_DIR']
        self.assertEqual(reports, '/tmp/ci-runner-reports')
        self.assertTrue(os.path.isdir(reports))
        with tempfile.TemporaryFile(dir=reports) as probe:
            self.assertEqual(probe.write(b"report probe"), 12)

    def test_checkout_writable(self):
        with tempfile.TemporaryFile(dir=".") as probe:
            self.assertEqual(probe.write(b"checkout probe"), 14)
