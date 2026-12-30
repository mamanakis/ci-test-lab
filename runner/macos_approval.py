"""Require an independent, recorded approval before allocating a macOS runner."""

import json
import os
import subprocess
import sys

APPROVAL_ENVIRONMENT = 'macos-approval'


def has_independent_approval(history, dispatcher_id):
    if not isinstance(history, list) or type(dispatcher_id) is not int or dispatcher_id <= 0:
        return False

    approved = False
    for review in history:
        if not isinstance(review, dict):
            continue
        environments = review.get('environments')
        if not isinstance(environments, list) or not any(
            isinstance(env, dict) and env.get('name') == APPROVAL_ENVIRONMENT
            for env in environments
        ):
            continue
        state = str(review.get('state', '')).lower()
        if state == 'rejected':
            return False
        user = review.get('user')
        if state == 'approved' and isinstance(user, dict) and user.get('type') == 'User':
            reviewer_id = user.get('id')
            if type(reviewer_id) is int and reviewer_id > 0 and reviewer_id != dispatcher_id:
                approved = True
    return approved


def main():
    if os.environ.get('GITHUB_RUN_ATTEMPT') != '1':
        print('macOS requires a new dispatch and approval; reruns are blocked.', file=sys.stderr)
        return 1
    try:
        dispatcher = int(os.environ['GITHUB_ACTOR_ID'])
        repo = os.environ['GITHUB_REPOSITORY']
        run_id = int(os.environ['GITHUB_RUN_ID'])
        if run_id <= 0:
            raise ValueError('invalid run ID')
        raw = subprocess.check_output(
            ['gh', 'api', '--hostname', 'github.com', '--method', 'GET',
             '-H', 'X-GitHub-Api-Version: 2026-03-10',
             f'repos/{repo}/actions/runs/{run_id}/approvals'],
            text=True, timeout=30,
        )
        history = json.loads(raw)
    except (KeyError, ValueError, OSError, subprocess.SubprocessError):
        print('Could not verify this run’s deployment approvals; macOS stays blocked.', file=sys.stderr)
        return 1

    if not has_independent_approval(history, dispatcher):
        print('No independent approval recorded for macos-approval. Configure required '
              'reviewers on that environment and submit a fresh request.', file=sys.stderr)
        return 1
    print('Verified a separate user approved this macOS request.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
