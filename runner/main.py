"""Fetch the requested public ref and run one fixed test adapter or entrypoint."""

import contextlib
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from .policy import (Rejected, SHA, checked_path, devcontainer, dispatch,
                     read_json)

LIMIT = 2 * 1024 * 1024
PYTEST = "pytest==8.4.2"
SOURCE = "/tmp/ci-runner-source"
REPORTS = "/tmp/ci-runner-reports"
CONTAINER_PYTHON = "/tmp/ci-runner-venv/bin/python"
ROOT = Path(__file__).resolve().parents[1]


class Failed(RuntimeError):
    def __init__(self, code, command):
        super().__init__(f"{command} exited with code {code}")
        self.code = code


def env_for_child():
    excluded = ("ACTIONS_", "GITHUB_", "RUNNER_", "GH_", "INPUT_", "GIT_CONFIG_")
    names = {"SSH_AUTH_SOCK", "GIT_ASKPASS", "SSH_ASKPASS", "PYTHONPATH", "NODE_AUTH_TOKEN",
             "NPM_TOKEN", "SYSTEM_ACCESSTOKEN", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
             "AWS_SESSION_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS", "AZURE_CLIENT_SECRET"}
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(excluded) and k.upper() not in names}
    env.update(CI="true", GIT_TERMINAL_PROMPT="0", PYTHONUNBUFFERED="1")
    return env


@contextlib.contextmanager
def workflow_commands_off():
    token = None
    if os.environ.get("GITHUB_ACTIONS") == "true":
        token = secrets.token_hex(32)
        print(f"::stop-commands::{token}", flush=True)
    try:
        yield
    finally:
        if token:
            print(f"\n::{token}::", flush=True)


class Log:
    def __init__(self, destination):
        self.destination = destination
        self.remaining = LIMIT

    def write(self, text):
        if self.remaining <= 0:
            return
        data = text.encode("utf-8", errors="replace")
        clipped = len(data) >= self.remaining
        data = data[:self.remaining]
        self.remaining -= len(data)
        data = data.decode("utf-8", errors="ignore")
        if clipped:
            data += "\n[log reached 2 MiB; subprocess output continues to be drained]\n"
        print(data, end="", flush=True)
        with self.destination.open("a", encoding="utf-8") as fh:
            fh.write(data)

    def cmd(self, argv, cwd=None, env=None, required=True, *, stdin=subprocess.DEVNULL):
        argv = [str(a) for a in argv]
        self.write("\n$ " + shlex.join(argv) + "\n")
        try:
            with subprocess.Popen(argv, cwd=cwd, env=env or env_for_child(), stdin=stdin,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
                assert proc.stdout is not None
                for chunk in iter(lambda: proc.stdout.readline(8192), b""):
                    self.write(chunk.decode("utf-8", errors="replace"))
                code = proc.wait()
        except FileNotFoundError as exc:
            raise RuntimeError(f"Tool not found: {argv[0]}") from exc
        if code and required:
            raise Failed(code, Path(argv[0]).name)
        return code


def fetch(url, ref, destination, log):
    """Fetch only once, then read the exact commit from detached HEAD."""
    env = {k: v for k, v in env_for_child().items() if not k.upper().startswith("GIT_")}
    empty_config = destination.parent / "git-config-empty"
    empty_config.touch()
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(empty_config),
               GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1")
    prefix = ["git", "-c", "credential.helper=", "-c", "http.followRedirects=false"]
    if SHA.fullmatch(ref):
        # GitHub fork networks may serve an object by SHA even when no branch
        # in the selected repo points to it. Require a published branch tip.
        heads = subprocess.run(prefix + ["ls-remote", "--heads", "--", url], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
        if heads.returncode:
            log.write(heads.stderr)
            raise Failed(heads.returncode, "git ls-remote")
        if not any(line.partition("\t")[0].lower() == ref.lower() for line in heads.stdout.splitlines()):
            raise Rejected("Requested SHA is not an advertised branch tip in this source repository. "
                           "Push a branch at that commit or submit a branch name.")
    log.cmd(["git", "init", "--quiet", "--template=", destination], env=env)
    log.cmd(prefix + ["fetch", "--no-recurse-submodules", "--no-tags", "--depth=1", "--", url, ref],
            cwd=destination, env=env)
    log.cmd(["git", "checkout", "--quiet", "--detach", "FETCH_HEAD"],
            cwd=destination, env=env)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=destination, env=env,
                                  text=True).strip()
    if not SHA.fullmatch(sha) or (SHA.fullmatch(ref) and ref.lower() != sha.lower()):
        raise RuntimeError("Fetched commit does not match the requested commit SHA")
    return sha


def remove_checkout_metadata(source):
    # Git packfiles can be read-only on Windows.
    def writable_retry(function, path, _error):
        os.chmod(path, 0o700)
        function(path)
    shutil.rmtree(source / ".git", onexc=writable_retry)


def npm_command():
    if os.name != "nt":
        return ["npm"]
    node = shutil.which("node")
    if node:
        roots = [Path(node).parent]
        npm = shutil.which("npm.cmd")
        if npm:
            roots.append(Path(npm).parent)
        for root in roots:
            cli = root / "node_modules" / "npm" / "bin" / "npm-cli.js"
            if cli.is_file():
                return [node, str(cli)]
    raise RuntimeError("Could not resolve npm-cli.js on Windows (requires a normal Node/npm installation)")


def prepare_plan(request, project, temp, reports, in_container):
    test, setup, args = (request[k] for k in ("test", "setup", "args"))
    python = "python3" if in_container else sys.executable
    prep = []
    npm = ["npm"] if in_container else (npm_command() if test == "npm" else ["npm"])
    if test == "entrypoint":
        entry = checked_path(project, request["entrypoint"])
        rel = "./" + entry.relative_to(project).as_posix()
        ext = entry.suffix.lower()
        if os.name == "nt" and not in_container and ext == ".sh":
            raise Rejected("Use a Linux profile for .sh entrypoints, or .ps1/.py on Windows")
        program = {".py": [python, "-u"], ".sh": ["bash", "--noprofile", "--norc"],
                   ".ps1": ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-File"],
                   ".js": ["node"], ".mjs": ["node"], ".cjs": ["node"]}[ext]
        command = program + [rel]
    elif test == "npm":
        if setup == "auto":
            if not any((project / name).is_file() for name in ("package-lock.json", "npm-shrinkwrap.json")):
                raise RuntimeError("npm auto setup needs a lockfile; commit one or use an entrypoint")
            prep.append(npm + ["ci"])
        command = npm + ["test"] + (["--"] if args else [])
    elif test == "go":
        command = ["go", "test"] + ([] if args else ["./..."])
    elif test == "cargo":
        command = ["cargo", "test"]
    else:
        if setup != "none" and (test == "pytest" or setup == "python-project"):
            venv = "/tmp/ci-runner-venv" if in_container else str(temp / "venv")
            prep.append([python, "-m", "venv", venv])
            if in_container:
                python = CONTAINER_PYTHON
            else:
                python = str(Path(venv) / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
            pip = [python, "-m", "pip", "--disable-pip-version-check", "install"]
            if test == "pytest":
                prep.append(pip + [PYTEST])
            if setup == "python-project":
                prep.append(pip + ["."])
            elif test == "pytest":
                for name in ("requirements-test.txt", "requirements-dev.txt", "requirements.txt"):
                    if (project / name).is_file() or (project / name).is_symlink():
                        checked_path(project, name)
                        prep.append(pip + ["-r", name])
                        break
        if test == "pytest":
            path = REPORTS + "/junit.xml" if in_container else str(reports / "junit.xml")
            command = [python, "-m", "pytest", "--junitxml=" + path]
        else:
            default = ["discover", "-s", "tests"] if (project / "tests").is_dir() else ["discover"]
            command = [python, "-m", "unittest"] + ([] if args else default)
    return prep, command + args


def stage_container_checkout(identifier, source, temp, log):
    # docker exec inherits the container's configured user. Let that user own
    # the extracted files rather than restoring host IDs or changing permissions
    # after docker cp under --cap-drop=ALL.
    log.cmd(["docker", "exec", identifier, "mkdir", "-m", "700", SOURCE, REPORTS])
    with tempfile.TemporaryFile(dir=temp) as stream:
        with tarfile.open(fileobj=stream, mode="w", dereference=False) as archive:
            for child in sorted(source.iterdir()):
                archive.add(child, arcname=child.name)
        stream.seek(0)
        # -o in extract mode means do not restore archive ownership (GNU/BusyBox).
        log.cmd(["docker", "exec", "-i", identifier, "tar", "-xof", "-", "-C", SOURCE],
                stdin=stream)


def run_container(request, plan, source, temp, test_reports, log, setup, command, state):
    image = plan.get("image")
    identifier = "ci-test-" + secrets.token_hex(8)
    if image:
        log.cmd(["docker", "pull", image])
    else:
        image = identifier + ":local"
        log.cmd(["docker", "build", "--file", plan["dockerfile"], "--tag", image, plan["context"]])
    user = ["--user", plan["user"]] if plan["user"] else []
    cwd = SOURCE + ("/" + request["project_dir"] if request["project_dir"] != "." else "")
    create = ["docker", "create", "--name", identifier, "--cap-drop=ALL",
              "--security-opt=no-new-privileges", "--pids-limit=512", "--env", "CI=true",
              "--env", "CI_TEST_RESULTS_DIR=" + REPORTS, *user, "--entrypoint", "/bin/sh",
              image, "-c", "while :; do sleep 3600; done"]
    try:
        log.cmd(create)
        log.cmd(["docker", "start", identifier])
        stage_container_checkout(identifier, source, temp, log)
        wrapped = ["docker", "exec", "--workdir", cwd, identifier]
        for part in setup:
            log.cmd(wrapped + part)
        state["status"] = "test_failed"
        try:
            log.cmd(wrapped + command)
        finally:
            # Copy a single known file. Do not follow a source-created symlink.
            tmp = temp / "container-junit.xml"
            in_container = REPORTS + "/junit.xml"
            if log.cmd(["docker", "exec", identifier, "test", "-f", in_container], required=False) == 0:
                if log.cmd(["docker", "cp", identifier + ":" + in_container, tmp], required=False) == 0:
                    if not tmp.is_symlink() and tmp.is_file() and tmp.stat().st_size <= LIMIT:
                        shutil.copyfile(tmp, test_reports / "junit.xml")
    finally:
        log.cmd(["docker", "rm", "--force", "--volumes", identifier], required=False)


def execute(inputs, own_repo, policy, reports, fetch_source=fetch):
    reports.mkdir(parents=True, exist_ok=True)
    log = Log(reports / "run.log")
    log.destination.write_text("CI test runner\n", encoding="utf-8")
    state = {"status": "policy_rejected", "tested_sha": None}
    with workflow_commands_off(), tempfile.TemporaryDirectory(prefix="ci-runner-") as temp:
        temp = Path(temp)
        source = temp / "src"
        test_reports = temp / "test-reports"
        test_reports.mkdir()
        try:
            request = dispatch(inputs, own_repo, policy)
            state.update({k: request[k] for k in ("source_repo", "requested_ref", "profile", "test",
                                                   "project_dir", "setup", "entrypoint", "args")})
            state["status"] = "source_failed"
            url = "https://github.com/" + request["source_repo"] + ".git"
            state["tested_sha"] = fetch_source(url, request["refspec"], source, log)
            remove_checkout_metadata(source)
            state["status"] = "policy_rejected"
            project = checked_path(source, request["project_dir"], directory=True)
            container = request["profile"] == "devcontainer"
            if container:
                plan = devcontainer(project, request["config"], request["allow_build"], policy["container_images"])
            state["status"] = "setup_failed"
            setup, command = prepare_plan(request, project, temp, test_reports, container)
            if container:
                run_container(request, plan, source, temp, test_reports, log, setup, command, state)
            else:
                env = env_for_child()
                env["CI_TEST_RESULTS_DIR"] = str(test_reports)
                for part in setup:
                    log.cmd(part, cwd=project, env=env)
                state["status"] = "test_failed"
                log.cmd(command, cwd=project, env=env)
            state.update(status="passed", exit_code=0)
        except Rejected as exc:
            state.update(status="policy_rejected", detail=str(exc))
        except (OSError, RuntimeError, subprocess.SubprocessError, tarfile.TarError) as exc:
            state["detail"] = str(exc)
            if isinstance(exc, Failed):
                state["exit_code"] = exc.code
        # Export only the known, bounded report; the test never receives the artifact directory.
        junit = test_reports / "junit.xml"
        if (not test_reports.is_symlink() and not junit.is_symlink()
                and junit.is_file() and junit.stat().st_size <= LIMIT):
            shutil.copyfile(junit, reports / "junit.xml")
        log.write("\nResult: " + json.dumps(state, ensure_ascii=True) + "\n")
    (reports / "result.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"## Remote test\n\n- Status: `{state['status']}`\n"
                     f"- Tested SHA: `{state['tested_sha'] or 'not fetched'}`\n")
    return 0 if state["status"] == "passed" else 1


def main():
    event = read_json(Path(os.environ["GITHUB_EVENT_PATH"]))
    return execute(event["inputs"], os.environ["GITHUB_REPOSITORY"], read_json(ROOT / "policy.json"),
                   Path(os.environ["CI_TEST_ARTIFACT_DIR"]))


if __name__ == "__main__":
    raise SystemExit(main())
