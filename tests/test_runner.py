import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from runner import main, policy, workflow_guard

ROOT = Path(__file__).resolve().parents[1]
SELF = 'example/runner'
TARGET = 'example/source'
POLICY = {'repositories': {'$self': {'dockerfile': True}, TARGET: {'dockerfile': False}},
          'container_images': ['python:3.12-slim']}


def inputs(**overrides):
    return dict({'source_repo': SELF, 'source_ref': 'work/tip', 'test': 'unittest'}, **overrides)


def git(cwd, *args):
    return subprocess.check_output(['git', *args], cwd=cwd, text=True).strip()


class PolicyTest(unittest.TestCase):
    def test_defaults_and_normalized_repository(self):
        req = policy.dispatch(inputs(source_repo='EXAMPLE/Source'), SELF, POLICY)
        self.assertEqual(req['source_repo'], TARGET)
        self.assertEqual(req['refspec'], 'refs/heads/work/tip')
        self.assertEqual(req['profile'], 'linux')
        self.assertFalse(req['allow_build'])

    def test_ref_types(self):
        for value, expected in [('feature/case-2', 'refs/heads/feature/case-2'),
                                ('refs/heads/main', 'refs/heads/main'), ('F' * 40, 'f' * 40)]:
            with self.subTest(value=value):
                self.assertEqual(policy.branch_spec(value), expected)
        for value in ('refs/tags/foo', '-not-ref', 'one//two', 'x..y', 'z/.test', 'p/a.lock', 'p/q.lock/r', 'a\nb'):
            with self.subTest(value=value), self.assertRaises(policy.Rejected):
                policy.branch_spec(value)

    def test_arguments_stay_data(self):
        req = policy.dispatch(inputs(test='entrypoint', entrypoint='entrypoint.py',
                                     args_json='["--label", "a; b $(literal) & c"]'), SELF, POLICY)
        self.assertEqual(req['args'], ['--label', 'a; b $(literal) & c'])
        for raw in ('{"arg":"one"}', '[0]', '["\\n"]', '["\\ud800"]', '[NaN]'):
            with self.subTest(raw=raw), self.assertRaises(policy.Rejected):
                policy.dispatch(inputs(args_json=raw), SELF, POLICY)
        with self.assertRaises(policy.Rejected):
            policy.dispatch(inputs(test='pytest', args_json='["--junit-xml=foo"]'), SELF, POLICY)

    def test_paths_and_entrypoint_selection(self):
        for value in ('../evil.py', '/abs', 'C:\\Windows', 'one//two', 'a/.git/b', 'x. ', 'dir/./file'):
            with self.subTest(value=value), self.assertRaises(policy.Rejected):
                policy.relative(value)
        with self.assertRaises(policy.Rejected):
            policy.dispatch(inputs(test='entrypoint', entrypoint='ci/hook.cmd'), SELF, POLICY)
        with self.assertRaises(policy.Rejected):
            policy.dispatch(inputs(devcontainer_config='.devcontainer/devcontainer.json'), SELF, POLICY)

    def test_symlink_is_not_a_selected_config(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / 'real.json').write_text('{}', encoding='utf-8')
            try:
                (project / '.devcontainer.json').symlink_to(project / 'real.json')
            except OSError:
                self.skipTest('OS does not grant symlink creation')
            with self.assertRaisesRegex(policy.Rejected, 'Symlinks'):
                policy.devcontainer(project, '', True, POLICY['container_images'])

    def test_jsonc_and_duplicate_keys(self):
        data = policy.json_load('{/* comment */"name":"https://x/,}","a":[1,],}', jsonc=True)
        self.assertEqual(data['a'], [1])
        self.assertTrue(data['name'].startswith('https://'))
        with self.assertRaisesRegex(policy.Rejected, 'Duplicate'):
            policy.json_load('{"image":"a","image":"b"}')

    def test_container_fixtures_and_build_opt_in(self):
        project = ROOT / 'fixtures' / 'container'
        direct = policy.devcontainer(project, '.devcontainer/image/devcontainer.json', False, POLICY['container_images'])
        self.assertEqual(direct, {'user': '', 'image': 'python:3.12-slim'})
        build = policy.devcontainer(project, '', True, POLICY['container_images'])
        self.assertEqual(build['context'], project)
        self.assertTrue(build['dockerfile'].is_file())
        self.assertEqual(build['user'], 'runner')
        with self.assertRaisesRegex(policy.Rejected, 'not enabled'):
            policy.devcontainer(project, '', False, POLICY['container_images'])

    def test_disallowed_container_settings_and_external_paths(self):
        cases = [({'image': 'random/image'}, 'not allowlisted'),
                 ({'image': 'python:3.12-slim', 'privileged': True}, 'privileged'),
                 ({'image': 'python:3.12-slim', 'runArgs': ['--privileged']}, 'runArgs'),
                 ({'image': 'python:3.12-slim', 'initializeCommand': 'echo policy'}, 'initializeCommand'),
                 ({'image': 'python:3.12-slim', 'features': {}}, 'features'),
                 ({'build': {'dockerfile': '../Dockerfile'}}, 'escapes'),
                 ({'build': {'dockerfile': 'Dockerfile', 'context': 'https://example.test'}}, 'relative')]
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / 'Dockerfile').write_text('FROM scratch\n', encoding='utf-8')
            for config, match in cases:
                with self.subTest(config=config), self.assertRaisesRegex(policy.Rejected, match):
                    (project / '.devcontainer.json').write_text(json.dumps(config), encoding='utf-8')
                    policy.devcontainer(project, '', True, POLICY['container_images'])

    def test_workflow_convention_guard(self):
        self.assertEqual(list(workflow_guard.errors('permissions:\n  contents: read\n')), [])
        for text in ('- uses: actions/checkout@main', 'contents: write', 'permissions: write-all',
                     'pull_request_target:', 'secrets: inherit', '- run: echo ${{ inputs.value }}'):
            self.assertTrue(list(workflow_guard.errors(text)), text)

    def test_normal_child_environment_does_not_receive_runner_credentials(self):
        additions = {'GH_TOKEN': 'not-exported', 'GITHUB_TOKEN': 'not-exported', 'ACTIONS_RUNTIME_TOKEN': 'not-exported',
                     'GITHUB_ENV': 'not-exported', 'AWS_SESSION_TOKEN': 'not-exported', 'SSH_AUTH_SOCK': 'not-exported'}
        with mock.patch.dict(os.environ, additions):
            env = main.env_for_child()
        self.assertFalse(additions.keys() & env.keys())
        self.assertEqual(env['CI'], 'true')


class FixtureCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.origin = self.root / 'synthetic-origin'
        git(self.root, 'init', '-b', 'work/tip', str(self.origin))
        git(self.origin, 'config', 'user.name', 'Test Fixture')
        git(self.origin, 'config', 'user.email', 'test@example.invalid')
        shutil.copytree(ROOT / 'fixtures', self.origin / 'fixtures')
        self.sha = self.commit('Initial fixture')

    def commit(self, msg):
        git(self.origin, 'add', '.')
        git(self.origin, 'commit', '-qm', msg)
        return git(self.origin, 'rev-parse', 'HEAD')

    def fetch(self, url, ref, destination, log):
        self.assertIn(url, {f'https://github.com/{SELF}.git', f'https://github.com/{TARGET}.git'})
        return main.fetch(str(self.origin), ref, destination, log)

    def execute(self, **overrides):
        destination = self.root / 'result'
        with contextlib.redirect_stdout(io.StringIO()):
            code = main.execute(inputs(**overrides), SELF, POLICY, destination, fetch_source=self.fetch)
        result = json.loads((destination / 'result.json').read_text(encoding='utf-8'))
        log = (destination / 'run.log').read_text(encoding='utf-8')
        return code, result, log

class ExecutionTest(FixtureCase):
    def test_distinct_source_repo_and_branch(self):
        code, result, log = self.execute(source_repo=TARGET, project_dir='fixtures/plain')
        self.assertEqual(code, 0, log)
        self.assertEqual(result['source_repo'], TARGET)
        self.assertEqual(result['tested_sha'], self.sha)
        self.assertIn('Ran 2 tests', log)

    def test_fetched_exact_sha_even_when_branch_advanced(self):
        git(self.origin, 'branch', 'pin/replay', self.sha)
        (self.origin / 'new.txt').write_text('advance', encoding='utf-8')
        new = self.commit('Advance the branch')
        code, result, log = self.execute(source_ref=self.sha, project_dir='fixtures/plain')
        self.assertEqual(code, 0, log)
        self.assertNotEqual(new, result['tested_sha'])
        self.assertEqual(self.sha, result['tested_sha'])

    def test_non_tip_sha_is_policy_rejected(self):
        (self.origin / 'new.txt').write_text('advance', encoding='utf-8')
        self.commit('Move the only branch')
        code, result, log = self.execute(source_ref=self.sha, project_dir='fixtures/plain')
        self.assertEqual((code, result['status'], result['tested_sha']), (1, 'policy_rejected', None), log)
        self.assertIn('not an advertised branch tip', result['detail'])

    def test_entrypoint_arguments_and_failure(self):
        code, result, log = self.execute(test='entrypoint', entrypoint='entrypoint.py',
            project_dir='fixtures/plain', args_json='["--label", "a; b & c", "--fail"]')
        self.assertEqual((code, result['status'], result['exit_code']), (1, 'test_failed', 7))
        self.assertIn('Received: a; b & c', log)

    def test_report_is_exported_even_when_test_fails(self):
        script = self.origin / 'fixtures' / 'plain' / 'report.py'
        script.write_text('from pathlib import Path\nimport os\n'
                          '(Path(os.environ["CI_TEST_RESULTS_DIR"]) / "junit.xml").write_text("<testsuites/>")\n'
                          'raise SystemExit(3)\n', encoding='utf-8')
        self.commit('Fail with report')
        code, result, log = self.execute(test='entrypoint', entrypoint='report.py', project_dir='fixtures/plain')
        self.assertEqual((code, result['status'], result['exit_code']), (1, 'test_failed', 3), log)
        self.assertEqual((self.root / 'result' / 'junit.xml').read_text(), '<testsuites/>')

    def test_rejection_precedes_fetch(self):
        code, result, log = self.execute(source_repo='another/not-allowed')
        self.assertEqual((code, result['status'], result['tested_sha']), (1, 'policy_rejected', None), log)
        self.assertNotIn('$ git', log)

    def test_container_rejection_precedes_docker(self):
        config = self.origin / 'fixtures/container/.devcontainer/devcontainer.json'
        config.write_text('{"image":"python:3.12-slim","initializeCommand":"touch bad-marker"}', encoding='utf-8')
        self.commit('Reject host hook before launching Docker')
        code, result, log = self.execute(profile='devcontainer', project_dir='fixtures/container')
        self.assertEqual((code, result['status']), (1, 'policy_rejected'), log)
        self.assertIn('initializeCommand', result['detail'])
        self.assertNotIn('$ docker', log)

    def test_nonexistent_branch_is_source_failure(self):
        code, result, log = self.execute(source_ref='no-such-branch')
        self.assertEqual((code, result['status']), (1, 'source_failed'), log)
        self.assertNotIn(' -m unittest', log)


class DockerPlanTest(unittest.TestCase):
    def test_docker_exec_keeps_arguments_and_does_not_mount_the_host(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            reports = temp / 'reports'
            reports.mkdir()
            source = temp / 'source'
            project = source / 'example'
            project.mkdir(parents=True)
            (project / 'test.py').write_bytes(b'# fixture\n')
            (source / '.fixture').write_bytes(b'hidden\n')
            archive_members = {}

            def command(argv, **kwargs):
                if 'tar' in argv:
                    with tarfile.open(fileobj=kwargs['stdin'], mode='r:') as archive:
                        for name in ('example/test.py', '.fixture'):
                            member = archive.extractfile(name)
                            self.assertIsNotNone(member)
                            archive_members[name] = member.read()
                if argv[:2] == ['docker', 'cp']:
                    Path(argv[-1]).write_bytes(b'<testsuites/>')
                return 0

            log = mock.Mock()
            log.cmd.side_effect = command
            state = {'status': 'setup_failed'}
            main.run_container({'project_dir': 'example'}, {'image': 'python:3.12-slim', 'user': 'dev'},
                               source, temp, reports, log, [], ['python3', 'test.py', 'a;b'], state)
            commands = [[str(v) for v in call.args[0]] for call in log.cmd.call_args_list]
            self.assertEqual(commands[0], ['docker', 'pull', 'python:3.12-slim'])
            create = commands[1]
            self.assertNotIn('--mount', create)
            self.assertNotIn('--privileged', create)
            self.assertIn('--cap-drop=ALL', create)
            self.assertEqual(create[create.index('--user') + 1], 'dev')
            self.assertIn('--security-opt=no-new-privileges', create)
            container = create[create.index('--name') + 1]
            mkdir = ['docker', 'exec', container, 'mkdir', '-m', '700', main.SOURCE, main.REPORTS]
            untar = ['docker', 'exec', '-i', container, 'tar', '-xof', '-', '-C', main.SOURCE]
            self.assertIn(mkdir, commands)
            self.assertIn(untar, commands)
            self.assertLess(commands.index(mkdir), commands.index(untar))
            self.assertEqual(archive_members, {'example/test.py': b'# fixture\n', '.fixture': b'hidden\n'})
            for args in (arg for arg in commands if arg[:2] == ['docker', 'exec']):
                self.assertNotIn('--user', args)
                self.assertNotIn('--privileged', args)
                self.assertNotIn('chmod', args)
            report_path = main.REPORTS + '/junit.xml'
            self.assertIn(['docker', 'exec', container, 'test', '-f', report_path], commands)
            self.assertEqual([c[2] for c in commands if c[:2] == ['docker', 'cp']], [container + ':' + report_path])
            self.assertEqual((reports / 'junit.xml').read_bytes(), b'<testsuites/>')
            inside = next(c for c in commands if '--workdir' in c)
            self.assertEqual(inside[-3:], ['python3', 'test.py', 'a;b'])
            self.assertEqual(inside[3], main.SOURCE + '/example')
            self.assertEqual(commands[-1][1], 'rm')

    def test_pytest_auto_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / 'requirements-test.txt').touch()
            prep, argv = main.prepare_plan({'test': 'pytest', 'setup': 'auto', 'args': ['-k', 'smoke']},
                                           project, project, project, False)
            self.assertEqual(prep[0][:3], [sys.executable, '-m', 'venv'])
            self.assertEqual(prep[1][-1], main.PYTEST)
            self.assertEqual(prep[2][-2:], ['-r', 'requirements-test.txt'])
            self.assertIn('--junitxml=' + str(project / 'junit.xml'), argv)
            self.assertEqual(argv[-2:], ['-k', 'smoke'])


@unittest.skipUnless(os.getenv('CI_TEST_LIVE_SMOKE') == '1', 'requires hosted Python package and Docker registry access')
class HostedSmokeTest(FixtureCase):
    def test_live_pytest(self):
        code, result, log = self.execute(test='pytest', project_dir='fixtures/plain', args_json='["-k","math"]')
        self.assertEqual(code, 0, log)
        self.assertEqual(result['status'], 'passed')
        self.assertIn('test_math', (self.root / 'result' / 'junit.xml').read_text(encoding='utf-8'))

    def test_live_dockerfile(self):
        code, result, log = self.execute(profile='devcontainer', project_dir='fixtures/container')
        self.assertEqual(code, 0, log)
        self.assertIn('Ran 2 tests', log)

    def test_live_docker_image(self):
        code, result, log = self.execute(profile='devcontainer', project_dir='fixtures/container',
                                         devcontainer_config='.devcontainer/image/devcontainer.json')
        self.assertEqual(code, 0, log)
        self.assertIn('Ran 2 tests', log)
