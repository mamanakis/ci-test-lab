# CI Test Runner

A public GitHub Actions test runner for agents working from Windows or another
restricted desktop. Dispatch a run with a **public GitHub repo, pushed branch or
commit SHA, and test arguments**. The runner fetches that source, runs the test
on a fresh hosted machine, and returns a run ID and reports. No per-run file,
workflow edit, target-repo Actions workflow, or source credential is needed.

- **Native**: Linux (Ubuntu 24.04) and Windows (Server 2022). macOS 15 (Arm)
  is available only by explicit dispatch and independent approval.
- **Test adapters**: pytest, unittest, npm, Go, Cargo, or a repo-owned script.
- **Optional Linux devcontainer**: an allowlisted image or an opted-in
  Dockerfile from the source ref. Nothing is required in native mode.
- **Outputs**: GitHub run status, exact fetched SHA, capped log, and optional
  JUnit XML, including on ordinary test failure. Separate requests can run in
  parallel; the client never guesses the latest run.

This is for **public, trusted test code**. Read [SECURITY.md](SECURITY.md) before
registering a source. No workflow or test process needs a repo-write credential.

## How a remote test runs

The [Remote test workflow](.github/workflows/remote-test.yml) runs in the lab
repo, while the code under test stays in the source repo. Dispatch returns
a run ID without waiting for the test to finish.

```mermaid
sequenceDiagram
    participant Agent as Agent on Windows
    participant Lab as CI test lab Actions
    participant Job as Hosted test job
    participant Source as Public source repo
    opt Source code changed
        Agent->>Source: Push test branch using the source Git credential
    end
    Agent->>Lab: Dispatch source repo, ref, and test arguments
    Lab-->>Agent: Return run ID and URL
    opt macOS was requested
        Lab->>Lab: Wait for and verify independent approval
    end
    Lab->>Job: Start the selected runner profile
    Agent->>Lab: Optionally poll status by run ID
    Job->>Source: Fetch the approved ref over HTTPS without a credential
    Source-->>Job: Return source at the tested commit
    Job->>Job: Run the requested test
    Job-->>Lab: Upload result.json, run.log, and optional JUnit XML
    Agent->>Lab: Download available artifacts by run ID
    Lab-->>Agent: Return artifacts for that run attempt
```

The dispatch credential stays with the agent's `gh` process. It is separate
from the source Git credential and is not passed to the test job.

## 1. Publish the runner from a blank slate

Unzip, open **PowerShell 7** inside the `ci-test-runner` directory (the one with
this README), and authenticate `gh` as the **maintainer**. Git, a current GitHub
CLI, and a configured Git author identity are required. If needed:

```powershell
gh auth login --hostname github.com --web --git-protocol https
gh auth refresh --hostname github.com --scopes workflow
gh auth setup-git --hostname github.com
```

The `workflow` scope above is for the maintainer's initial workflow push, **not**
for the agent's dispatch credential. Use this in your maintainer session, not a
shell with an agent `GH_TOKEN` overriding it. Review the tree before publishing.

```powershell
$RunnerRoot = (Get-Location).Path
if (-not (Test-Path '.github/workflows/remote-test.yml')) { throw 'Open the extracted runner directory first.' }
if (Test-Path '.git') { throw 'This initialization block is for a new checkout only.' }
$owner = gh api --hostname github.com user --jq .login
if ($LASTEXITCODE -ne 0 -or -not $owner) { throw 'Authenticate gh as the maintainer.' }
$repoOwner = Read-Host "Runner owner (Enter for $owner; or specify your organization)"
if ($repoOwner) { $owner = $repoOwner }
$repoName = Read-Host 'New runner repo name (Enter for ci-test-runner)'
if (-not $repoName) { $repoName = 'ci-test-runner' }
$RunnerRepo = "$owner/$repoName"
git init -b main
if ($LASTEXITCODE -ne 0) { throw 'git init failed.' }
git add -- .
if ($LASTEXITCODE -ne 0) { throw 'git add failed.' }
git commit -m 'Initialize public CI test runner'
if ($LASTEXITCODE -ne 0) { throw 'Commit failed; check Git author settings.' }
gh repo create $RunnerRepo --public --source . --remote origin --push
if ($LASTEXITCODE -ne 0) { throw 'Repo creation or push failed; inspect GitHub before retrying.' }
```

For an organization-owned repo, use only the organization that approved the
work and in which you have repo-creation access. If it requires reviewed PRs, the mutation
examples in this README are **maintainer operations**; use the normal PR path
instead of pushing directly to the default branch after protection is on.

### GitHub settings (runner repo only)

1. Confirm `main` is the default branch and that you can see **Remote test**
   under **Actions**. It must be committed on the default branch for dispatch.
2. In **Settings → Actions → General**, enable Actions. For the strict setup,
   select the policy allowing specified actions/workflows and add the following
   reviewed pins. Do not enable broad wildcard allowances for this repo. If the
   setting is managed at organization level, ask the maintainer to apply the
   allowlist there. Enable the full-length SHA requirement if available.

   ```text
   actions/checkout@de0fac2e4500dabe0009e67214ff5f5447ce83dd
   actions/setup-python@a309ff8b426b58ec0e2a45f0f869d46889d02405
   actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9
   ```

3. Set default **Workflow permissions** to **Read repository contents and
   packages permissions**. Leave Actions PR creation/approval disabled. Do not
   add secrets or attach self-hosted runners. Check that organization-level
   secrets are not exposed to this repo either.
4. Protect `main` using **Settings → Rules → Rulesets** (or a branch protection
   rule): require reviewed PRs and disallow force pushes/deletion. Give the
   agent no general repository write access on this repo. Changes to the
   dispatch workflow, allowlist, tool versions, and policies are maintainer work.

### Give the agent separate source and dispatch access

| Where | Access needed |
|---|---|
| **Runner repo — request, poll, download** | Set up an authorized identity's fine-grained PAT scoped **only to the runner repo**, **Actions: Read and write**, no write access under **Contents** or **Workflows**. This permission can also manage runs; it is not dispatch-only. A GitHub App installed on just the runner repo with `Actions: write` is the automation alternative; supply an installation token through your approved local credential mechanism. |
| **Source repo — fetch & test** | No credentials needed for the runner; Git-over-HTTPS is anonymous. Maintainer must list the public source in `policy.json`. The source repo does not need Actions enabled for this runner. |
| **Source repo — agent pushes its worktree** | Give the agent a separate Git credential (for example an authorized SSH key or a separate source-scoped credential with **Contents: Read and write**) if it will create or update test branches. This is independent of the runner's dispatch auth. Protect the source default branch normally. |

On GitHub.com the PAT settings are under your profile **Settings → Developer
settings → Personal access tokens → Fine-grained tokens**. Select the proper
resource owner and the one runner repo. Organization approval may be required;
fine-grained user tokens have limitations for outside collaborators. If you
cannot get a token for the runner with the intended narrow access, use a
repo-scoped GitHub App rather than handing the agent your maintainer credential.

Put the authorized dispatch token in `GH_TOKEN` **only in the agent's local
PowerShell process** (from an approved credential store). `gh` honors it without
interactive login. Do not paste tokens into agent prompts, shell arguments,
source, or Actions settings. If `git` is configured to authenticate using `gh`,
push your source using the separate source identity **before** setting the
runner-only `GH_TOKEN`, or use SSH for source pushes. A personal `gh auth login`
can dispatch on a repo where its user already has adequate write access, but
that credential is not the least-privilege handoff to an agent.

## 2. Run the bundled smoke tests

In the same setup session (`$RunnerRoot` and `$RunnerRepo` already resolved),
run a no-dependency test, then the Dockerfile profile. The second test exercises
a non-root container. Both use `$self` already in `policy.json`; no other repo
is needed for this first check.

```powershell
$client = Join-Path $RunnerRoot 'scripts/ci-run.ps1'
& $client -RunnerRepo $RunnerRepo -SourceRepo $RunnerRepo -SourceRef main `
    -ProjectDir fixtures/plain -Test unittest -Watch -Download
& $client -RunnerRepo $RunnerRepo -SourceRepo $RunnerRepo -SourceRef main `
    -ProjectDir fixtures/container -Profile devcontainer -Test unittest -Watch -Download
```

Try image-only mode by adding `-DevcontainerConfig .devcontainer/image/devcontainer.json`
to the second call. To exercise pytest or failure collection:

```powershell
& $client -RunnerRepo $RunnerRepo -SourceRepo $RunnerRepo -SourceRef main `
    -ProjectDir fixtures/plain -Test pytest -ArgsJson '["-k","math"]' -Watch -Download
& $client -RunnerRepo $RunnerRepo -SourceRepo $RunnerRepo -SourceRef main `
    -ProjectDir fixtures/plain -Test entrypoint -Entrypoint entrypoint.py `
    -ArgsJson '["--label","a literal ; value","--fail"]' -Watch -Download
```

The last command is **expected to fail** with test exit code 7; the client
fetches the artifact before signaling failure. `verify.yml` runs the offline
harness tests on Linux and Windows and a real pytest/Docker smoke on pushes
to `main` on Ubuntu.

## 3. Test a branch in a different public repo

As maintainer, add `owner/repo` to `policy.json` on the runner default branch.
Set `dockerfile: false` for native tests and allowlisted image-only containers;
set it to `true` only where you permit that source's Dockerfiles to execute.
Do not add a wildcard. A normal target repo needs **no** test-runner config.

This example works against a public source checkout that is already on GitHub.
Run from the **source** worktree, keeping `$RunnerRoot` and `$RunnerRepo` from
setup or set them by opening the runner checkout first and running the three
lines below. For fork-based work, explicitly select the fork as the source
repo if `gh repo view` resolves to upstream.

```powershell
# From the runner checkout, to recover variables in a new PowerShell session:
$RunnerRoot = (Get-Location).Path
$RunnerRepo = gh repo view --json nameWithOwner --jq .nameWithOwner
$client = Join-Path $RunnerRoot 'scripts/ci-run.ps1'
```

```powershell
# From the source worktree, after pushing your branch with the source credential:
$SourceRepo = gh repo view --json nameWithOwner --jq .nameWithOwner
if ($LASTEXITCODE -ne 0 -or -not $SourceRepo) { throw 'Cannot identify source repo.' }
$SourceRef = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Cannot identify source commit.' }
# Dispatch only. The returned object has RunId and Url.
$run = & $client -RunnerRepo $RunnerRepo -SourceRepo $SourceRepo -SourceRef $SourceRef `
    -Test pytest -ArgsJson '["-k","smoke"]'
$run
# Later, or in another agent step using this exact run ID:
& $client -RunnerRepo $RunnerRepo -RunId $run.RunId -Watch -Download
```

Omit `-SourceRepo` to infer it from the current source checkout. Omit
`-SourceRef` to have the client confirm that the current local branch tip is
published under that branch name, then submit the exact SHA. A supplied branch
is resolved once when the runner fetches it, so prefer the commit SHA if more
pushes can arrive while a job is queued. Uncommitted/unpushed changes are not
included. For a full SHA, the runner requires an advertised branch **tip**
in the selected repo, not just a Git object GitHub can resolve. If the only
branch at that commit moved, push a new test branch at the recorded SHA to
replay it.

**Don't have a second project yet?** As maintainer, from the runner setup session
create a disposable fixture repo, allow it, then submit its **agent/smoke** branch:

```powershell
$fixtureName = Read-Host 'New public fixture repo name (Enter for ci-test-fixture)'
if (-not $fixtureName) { $fixtureName = 'ci-test-fixture' }
$SourceRepo = "$($RunnerRepo.Split('/')[0])/$fixtureName"
$fixtureRoot = Join-Path (Split-Path -Parent $RunnerRoot) $fixtureName
if (Test-Path $fixtureRoot) { throw "Choose a new fixture directory: $fixtureRoot" }
New-Item -ItemType Directory -Path $fixtureRoot | Out-Null
Copy-Item -LiteralPath (Join-Path $RunnerRoot 'fixtures') -Destination $fixtureRoot -Recurse -Force
Push-Location $fixtureRoot
try {
    git init -b main
    if ($LASTEXITCODE -ne 0) { throw 'Fixture git init failed.' }
    git add -- .
    if ($LASTEXITCODE -ne 0) { throw 'Fixture git add failed.' }
    git commit -m 'Add CI runner fixtures'
    if ($LASTEXITCODE -ne 0) { throw 'Fixture commit failed.' }
    gh repo create $SourceRepo --public --source . --remote origin --push
    if ($LASTEXITCODE -ne 0) { throw 'Fixture publication failed.' }
    git switch -c agent/smoke
    if ($LASTEXITCODE -ne 0) { throw 'Fixture branch creation failed.' }
    git push -u origin agent/smoke
    if ($LASTEXITCODE -ne 0) { throw 'Fixture branch push failed.' }
} finally { Pop-Location }
$policyFile = Join-Path $RunnerRoot 'policy.json'
$p = Get-Content -LiteralPath $policyFile -Raw | ConvertFrom-Json -AsHashtable
$p['repositories'][$SourceRepo] = @{ dockerfile = $false }
$p | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $policyFile -Encoding utf8
```

Commit that policy change through your usual PR route. Once it is on the
runner default branch, run:

```powershell
$client = Join-Path $RunnerRoot 'scripts/ci-run.ps1'
& $client -RunnerRepo $RunnerRepo -SourceRepo $SourceRepo -SourceRef 'agent/smoke' `
    -ProjectDir fixtures/plain -Test unittest -Watch -Download
```

### Direct `gh` usage (no helper required)

With `$RunnerRepo`, `$SourceRepo`, and `$SourceRef` set as above:

```powershell
$default = gh api "repos/$RunnerRepo" --jq .default_branch
if ($LASTEXITCODE -ne 0 -or -not $default) { throw 'Could not read runner default branch.' }
$body = @{ ref = $default; inputs = @{
    source_repo = $SourceRepo; source_ref = $SourceRef; profile = 'linux'; test = 'unittest'
    project_dir = 'fixtures/plain'
} } | ConvertTo-Json -Depth 5 -Compress
$response = $body | gh api --hostname github.com -H 'X-GitHub-Api-Version: 2026-03-10' `
    --method POST "repos/$RunnerRepo/actions/workflows/remote-test.yml/dispatches" --input -
if ($LASTEXITCODE -ne 0 -or -not $response) { throw 'Dispatch failed or run ID missing; check Actions before retrying.' }
$id = ($response | ConvertFrom-Json).workflow_run_id
if (-not $id) { throw 'Run ID missing; check Actions before retrying.' }
gh run view $id --repo $RunnerRepo --json status,conclusion,url
# After a failed run:
gh run view $id --repo $RunnerRepo --log-failed
# After a completed run; exact attempt number avoids ambiguity after reruns:
$attempt = gh api "repos/$RunnerRepo/actions/runs/$id" --jq .run_attempt
gh run download $id --repo $RunnerRepo --name "results-$attempt" --dir "results/$id-$attempt"
```

`gh run watch` does not support authentication with fine-grained PATs (Checks
read permission is unavailable to those tokens). The included client polls
`GET /actions/runs/{run_id}` instead. It does not cancel a run when its local
wait times out. Re-run using the SHA recorded in `result.json` if you are
investigating a moving branch. A GitHub rerun of a branch-based request can
fetch a newer commit because the source branch is an input, not the workflow ref.

## Test inputs and environment

| Input | How to use it |
|---|---|
| `source_repo`, `source_ref` | Required: allowlisted `owner/repo` and a branch (`main`, `feature/x`), `refs/heads/...`, or full SHA at a published branch tip. No raw remote URL. |
| `profile` | `linux` (default), `windows`, `macos` ([approval required](#macos-optional-human-approved-runs)), or `devcontainer`. Native profiles use the ordinary hosted image and Python 3.12; other tool versions are those shipped on the image. Use Docker or a repo-owned setup script for additional versions. |
| `test` | `pytest` (default), `unittest`, `npm`, `go`, `cargo`, or `entrypoint`. |
| `project_dir` | Repo-relative working directory, default `.`. Paths use `/`, including from Windows. |
| `entrypoint` | Required only for `test=entrypoint`: checked-in file relative to `project_dir`. `.py`, `.ps1`, `.js`, `.mjs`, `.cjs`, or `.sh` (Linux/macOS/container). The runtime must exist on the chosen runner or in the image. |
| `args_json` | A JSON array of separate arguments, not a shell command. The dispatcher does not evaluate shell snippets, download arbitrary dispatch scripts, or register workflows from the target checkout. |
| `setup` | `auto` (default), `none`, or `python-project`. Use `none` when the environment already has its dependencies. |
| `devcontainer_config` | Project-relative `devcontainer.json` or `.devcontainer.json` override for the `devcontainer` profile only. Default lookup: `.devcontainer/devcontainer.json`, then `.devcontainer.json`. |

| Adapter | Default behavior |
|---|---|
| **pytest** | Isolated Python virtual env in `auto`/`python-project`; installs runner default pytest, then either the first present `requirements-test.txt`, `requirements-dev.txt`, `requirements.txt` in `auto`, or `pip install .` in `python-project`. The chosen requirements file can include other requirements or pin its own pytest. `none` skips all installs. Examples: `'["tests/test_widget.py"]'`, `'["-k","smoke"]'`. The runner sets the JUnit output path. |
| **unittest** | `python -m unittest discover`, selecting `tests/` when present. Explicit args replace `discover …` (e.g., `'["discover","-s","specs"]'`). `python-project` installs the project in a venv first. |
| **npm** | `npm ci` in `auto` (requires a lockfile), then `npm test` with args after `--`. `none` skips `npm ci`. The Windows adapter expects standard Node/npm installation layout. |
| **Go / Cargo** | `go test ./...` or `cargo test`; with explicit Go args, include a package path as needed. Toolchains fetch their normal public dependencies. |
| **entrypoint** | Runs a committed script with a known interpreter and separate argv. The script owns dependency setup and test selection; use this for Pester, `mise run test`, custom builds, or requirements beyond the built-in adapters. |

### macOS: optional, human-approved runs

macOS is not part of the push or pull-request verification matrix. To run a
macOS test, a maintainer must first configure an Actions environment:

1. Open **Settings → Environments** and create or edit `macos-approval`.
2. Enable **Required reviewers** and add a human reviewer. Enable **Prevent
   self-review**, and disable **Allow administrators to bypass configured
   protection rules**. Under deployment branches and tags, allow only the
   lab's default branch. Do not store secrets in this environment.
3. Dispatch **Remote test** with the `macos` profile. An authorized reviewer
   who did not dispatch it must use **Review deployments → Approve and
   deploy** on that run. The Ubuntu approval job verifies GitHub's recorded
   approval before the test can reach a macOS runner. The approval job does
   not check out or execute the target source.

If the agent dispatches as your GitHub identity (including through your PAT),
you cannot also approve that request. Keep the approval identity separate
from the credentials available to the agent. If there is no separate reviewer,
leave macOS unused. A missing or unprotected environment, an unverified or
rejected approval, and reruns cannot start macOS. Submit a fresh request for
another macOS attempt; a skipped rerun is not test evidence. Do not rerun old
workflow revisions from before this gate existed.

The required **Verify runner** checks are Linux and Windows only. Remove
any existing `test (macos-15)` requirement from the default-branch ruleset
before merging this change; GitHub will no longer receive that check.

### PowerShell entrypoint example

This example assumes the source repo already provisions Pester:

```powershell
# ci/test.ps1 in the source repo
param([string]$Path = 'tests')
$cfg = New-PesterConfiguration
$cfg.Run.Path = $Path
$cfg.Run.Exit = $true
$cfg.TestResult.Enabled = $true
$cfg.TestResult.OutputFormat = 'JUnitXml'
$cfg.TestResult.OutputPath = Join-Path $env:CI_TEST_RESULTS_DIR 'junit.xml'
Invoke-Pester -Configuration $cfg
```

Dispatch it using `-Profile windows -Test entrypoint -Entrypoint ci/test.ps1`
(and `-ArgsJson '["-Path","tests/Foo.Tests.ps1"]'` if needed). If Pester isn't
installed, install your approved version in the entrypoint or in the image;
the starter does not silently fetch Pester for you. In any adapter, only
`junit.xml` written inside `$CI_TEST_RESULTS_DIR` (or `$env:CI_TEST_RESULTS_DIR`)
is collected as an optional report. Inputs and output are public. Don't pass
secrets or full live environment data. Using third-party runtimes or packages
requires your organization's approval where applicable.

### How the job chooses an environment

Native profiles do not need a devcontainer declaration. For the optional
Linux devcontainer profile, the job checks the declaration before it pulls an
image or builds a Dockerfile.

```mermaid
flowchart TD
    Dispatch["Dispatch a remote test"] -->|Non-macOS| Request["Validate source repo, ref, and test inputs"]
    Dispatch -->|macOS| Approval["Verify independent approval on Ubuntu"]
    Approval -->|Verified| Request
    Approval -->|Not verified| Blocked["No macOS runner starts"]
    Request -->|Rejected| Policy["policy_rejected"]
    Request -->|Allowed| Fetch["Fetch source and record the tested SHA"]
    Fetch -->|Fetch fails| SourceFailed["source_failed"]
    Fetch -->|SHA is not a published branch tip| Policy
    Fetch -->|Fetched| Project["Validate the selected project path"]
    Project -->|Rejected| Policy
    Project -->|Valid| Profile{"Which profile?"}
    Profile -->|Linux, Windows, or approved macOS| Native["Use the native hosted environment"]
    Profile -->|Devcontainer| Config["Check devcontainer.json and image or build policy"]
    Config -->|Rejected| Policy
    Config -->|Allowed| Container["Pull image or build Dockerfile, then start container"]
    Container -->|Container setup fails| SetupFailed["setup_failed"]
    Native --> Setup["Set up test dependencies as requested"]
    Container --> Setup
    Setup -->|Setup fails| SetupFailed
    Setup -->|Ready| Test["Run the test in the selected environment"]
    Test -->|Passes| Passed["passed"]
    Test -->|Fails| TestFailed["test_failed"]
```

These are runner statuses in `result.json`, not GitHub's run conclusions. The
workflow attempts to upload diagnostics on ordinary failures; canceled or
timed-out jobs may not have an artifact.

### Devcontainer mode: deliberately limited v1

The runner consumes a practical single-container subset of `devcontainer.json`
(JSON or JSON with comments and trailing commas). It is **not** the full Dev
Containers CLI, and it never starts a Codespace. It understands:

- `image` matching `policy.json` `container_images`; **or** `build` with
  `dockerfile` and optional `context`. Build paths resolve relative to the
  declaration and must stay inside the selected project. Dockerfile builds
  require explicit per-source opt-in. The image must be Linux and have a POSIX
  shell, core utilities (including `tar` with `-o` support in extract mode),
  and the test tools. The configured user needs a writable `/tmp`. Put OS-level
  setup in the Dockerfile or a reviewed public image.
- Optional `remoteUser` (preferred) or `containerUser`; the image user is used
  otherwise. Editor/port metadata and user-UID update or command-override
  settings listed in `runner/policy.py` are accepted but ignored. No ports are
  published. Source files are unpacked as the configured test user, not
  bind-mounted from the host. No extra container capabilities are granted.
- No Features, Compose, lifecycle commands (including `initializeCommand`),
  arbitrary mounts, privileged mode, arbitrary `runArgs`, or forwarded host
  environment. Unknown keys fail closed with the key name **before build or
  launch**. Use a separate **CI-specific committed devcontainer config** if the
  team's Codespaces config needs these unsupported settings. There is no file
  to commit for each invocation.

A minimal starting declaration is the [image fixture](fixtures/container/.devcontainer/image/devcontainer.json).
See the [Dockerfile fixture](fixtures/container/.devcontainer/devcontainer.json)
for a source-owned environment build. Image tags may move; use approved
digests and dependency lockfiles if you need repeatable toolchains.

## Results, maintenance, and limits

- `result.json`: `passed`, `test_failed`, `policy_rejected`, `source_failed`, or
  `setup_failed`, plus the exact fetched SHA when available. GitHub run status
  is separate. A canceled/timed-out job or failed workflow bootstrap can have no
  artifact. `run.log` and JUnit collection are limited to about 2 MiB each.
- Keep the seven-day artifacts, 25-minute job timeout, and per-run concurrency
  until real usage suggests changes. Independent agents don't share a cancel
  group. GitHub-hosted queue and public usage limits still apply.
- `runner/policy.py` is the pre-execution gate. `runner/workflow_guard.py` checks
  the conventions of *this* repo; it is not a full YAML analyzer. No target
  repository's `.github` definitions run automatically. For maintainer changes,
  update action pins in **both** workflows, the guard, and the platform allowlist
  together. Optional deeper review: run `actionlint` and `zizmor` on workflow
  changes using approved tooling.
- The snapshot is shallow; tags, history, Git LFS hydration and submodules are
  not supplied, and `.git` is removed. A repo-owned entrypoint can provision
  additional **public** dependencies as authorized. This pilot does not handle
  private repos, private registry creds, image pushing, or publishing releases.
- Local checks (Python 3.12 and Git):

  ```powershell
  python -m runner.workflow_guard
  python -m unittest discover -s tests -v
  ```

  To exercise real Docker plus pytest from a Linux checkout with `docker`,
  registry access, and access to PyPI, set `CI_TEST_LIVE_SMOKE=1` and run the
  same test command. Do not use a shared or persistent runner for target code.

### How the lab verifies itself

The [Verify runner workflow](.github/workflows/verify.yml) checks changes to
the lab itself. It is separate from agent-dispatched tests of source repos.

```mermaid
flowchart TD
    Change["Push to main or open/update a pull request"]
    Change --> Matrix["Start Linux and Windows verification jobs"]
    Matrix --> Checks["Check workflow conventions and run the harness tests"]
    Checks -->|Windows| PowerShell["Check PowerShell client syntax"]
    Checks -->|Linux push to main| Smoke["Run hosted pytest and Docker smoke tests"]
```

### References

- [GitHub manual workflow dispatch](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)
- [GitHub REST workflow endpoints](https://docs.github.com/en/rest/actions/workflows)
- [GitHub Actions repository settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository)
- [GitHub fine-grained personal access tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)
- [Dev Container reference](https://containers.dev/implementors/spec/)
