#requires -Version 7.0
[CmdletBinding(DefaultParameterSetName = 'Submit')]
param(
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$')]
    [string]$RunnerRepo,
    [Parameter(ParameterSetName = 'Submit')][string]$SourceRepo,
    [Parameter(ParameterSetName = 'Submit')][string]$SourceRef,
    [Parameter(ParameterSetName = 'Submit')]
    [ValidateSet('linux', 'windows', 'macos', 'devcontainer')][string]$Profile = 'linux',
    [Parameter(ParameterSetName = 'Submit')]
    [ValidateSet('pytest', 'unittest', 'npm', 'go', 'cargo', 'entrypoint')][string]$Test = 'pytest',
    [Parameter(ParameterSetName = 'Submit')][string]$ProjectDir = '.',
    [Parameter(ParameterSetName = 'Submit')][string]$Entrypoint = '',
    [Parameter(ParameterSetName = 'Submit')][string]$ArgsJson = '[]',
    [Parameter(ParameterSetName = 'Submit')]
    [ValidateSet('auto', 'none', 'python-project')][string]$Setup = 'auto',
    [Parameter(ParameterSetName = 'Submit')][string]$DevcontainerConfig = '',
    [Parameter(Mandatory, ParameterSetName = 'Existing')][long]$RunId,
    [switch]$Watch,
    [switch]$Download,
    [string]$Destination = 'results',
    [ValidateRange(1, 240)][int]$WatchMinutes = 40
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$version = 'X-GitHub-Api-Version: 2026-03-10'

if ($PSCmdlet.ParameterSetName -eq 'Submit') {
    if (-not $SourceRepo) {
        $SourceRepo = gh repo view --json nameWithOwner --jq .nameWithOwner
        if ($LASTEXITCODE -ne 0 -or -not $SourceRepo) { throw 'Run from a source checkout or specify -SourceRepo.' }
    }
    if ($SourceRepo -notmatch '^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$') { throw 'SourceRepo must be a GitHub.com owner/repo.' }
    if (-not $SourceRef) {
        $SourceRef = git branch --show-current
        if ($LASTEXITCODE -ne 0 -or -not $SourceRef) { throw 'Specify -SourceRef (branch or SHA).' }
        $local = git rev-parse HEAD
        if ($LASTEXITCODE -ne 0) { throw 'Failed to read current source commit.' }
        # Pin what was actually pushed, not a stale/conflicting branch value.
        $published = git ls-remote --exit-code --heads "https://github.com/$SourceRepo.git" "refs/heads/$SourceRef"
        if ($LASTEXITCODE -ne 0 -or -not $published -or ($published -split '\s+')[0] -ne $local) {
            throw 'Current branch tip is not on that source repo. Push your branch or supply -SourceRef explicitly.'
        }
        $SourceRef = $local
    }
    $default = gh api --hostname github.com "repos/$RunnerRepo" --jq .default_branch
    if ($LASTEXITCODE -ne 0 -or -not $default) { throw 'Could not determine runner default branch.' }
    $body = @{
        ref = $default
        inputs = @{
            source_repo = $SourceRepo; source_ref = $SourceRef; profile = $Profile; test = $Test
            project_dir = $ProjectDir; entrypoint = $Entrypoint; args_json = $ArgsJson
            setup = $Setup; devcontainer_config = $DevcontainerConfig
        }
    } | ConvertTo-Json -Depth 4 -Compress
    $response = $body | gh api --hostname github.com -H $version --method POST `
        "repos/$RunnerRepo/actions/workflows/remote-test.yml/dispatches" --input -
    if ($LASTEXITCODE -ne 0 -or -not $response) { throw 'Dispatch failed or gave no run ID. Check Actions before retrying.' }
    $run = $response | ConvertFrom-Json
    if (-not $run.PSObject.Properties['workflow_run_id'] -or -not $run.workflow_run_id) {
        throw 'GitHub did not return a run ID. Check Actions before retrying.'
    }
    $RunId = [long]$run.workflow_run_id
    [pscustomobject]@{ RunId = $RunId; Url = $run.html_url }
}

if ($RunId -lt 1) { throw 'Run ID must be positive.' }
if ($Watch -or $Download -or $PSCmdlet.ParameterSetName -eq 'Existing') {
    $deadline = (Get-Date).AddMinutes($WatchMinutes)
    $prior = ''
    do {
        $status = gh api --hostname github.com -H $version "repos/$RunnerRepo/actions/runs/$RunId"
        if ($LASTEXITCODE -ne 0) { throw "Could not read run $RunId." }
        $run = $status | ConvertFrom-Json
        if ($prior -ne $run.status) { Write-Host "Run ${RunId}: $($run.status)"; $prior = $run.status }
        if (-not $Watch -or $run.status -eq 'completed') { break }
        if ((Get-Date) -ge $deadline) { throw "Watch deadline reached; GitHub run $RunId may still be active." }
        Start-Sleep -Seconds 5
    } while ($true)
    if ($Download) {
        if ($run.status -ne 'completed') { throw 'Use -Watch -Download to wait, or download after completion.' }
        $outputDir = Join-Path $Destination "$RunId-$($run.run_attempt)"
        gh run download $RunId --repo "github.com/$RunnerRepo" --name "results-$($run.run_attempt)" --dir $outputDir
        if ($LASTEXITCODE -ne 0) { throw "No matching artifact or download failed for run $RunId. Read its logs." }
        Write-Host "Results: $outputDir"
    }
    [pscustomobject]@{ RunId = $RunId; Url = $run.html_url; Status = $run.status; Conclusion = $run.conclusion }
    if ($Watch -and $run.conclusion -ne 'success') { throw "Run $RunId concluded: $($run.conclusion)" }
}
