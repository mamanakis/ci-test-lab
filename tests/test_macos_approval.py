import contextlib
import io
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from runner.macos_approval import has_independent_approval, main


class MacosApprovalTest(unittest.TestCase):
    def record(self, state='approved', reviewer=2, kind='User', environment='macos-approval'):
        return {'state': state, 'user': {'id': reviewer, 'type': kind},
                'environments': [{'name': environment}]}

    def test_independent_user_approval(self):
        self.assertTrue(has_independent_approval([self.record()], 1))

    def test_approval_is_required_for_this_environment(self):
        for history in ([], [self.record(environment='other')], {'state': 'approved'},
                        [self.record(reviewer=1)], [self.record(kind='Bot')],
                        [self.record(reviewer=True)], [self.record(reviewer=None)],
                        [self.record(state='pending')], [self.record(state='rejected')]):
            with self.subTest(history=history):
                self.assertFalse(has_independent_approval(history, 1))

    def test_rejection_blocks_even_with_approval(self):
        self.assertFalse(has_independent_approval([self.record(), self.record(state='rejected')], 1))

    def invoke(self, response=None, attempt='1', error=None):
        env = {'GITHUB_RUN_ATTEMPT': attempt, 'GITHUB_ACTOR_ID': '1',
               'GITHUB_REPOSITORY': 'owner/ci-test-lab', 'GITHUB_RUN_ID': '12345'}
        with patch.dict(os.environ, env, clear=True), patch(
            'runner.macos_approval.subprocess.check_output', return_value=response, side_effect=error,
        ) as request, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = main()
        return result, request

    def test_api_uses_read_only_run_specific_endpoint(self):
        result, request = self.invoke(json.dumps([self.record()]))
        self.assertEqual(result, 0)
        command = request.call_args.args[0]
        self.assertEqual(command[-1], 'repos/owner/ci-test-lab/actions/runs/12345/approvals')
        self.assertEqual(command[command.index('--method') + 1], 'GET')

    def test_rerun_cannot_reuse_an_approval(self):
        result, request = self.invoke(json.dumps([self.record()]), attempt='2')
        self.assertEqual(result, 1)
        request.assert_not_called()

    def test_api_failure_or_invalid_response_blocks(self):
        self.assertEqual(self.invoke(error=subprocess.CalledProcessError(1, 'gh'))[0], 1)
        self.assertEqual(self.invoke('not json')[0], 1)
