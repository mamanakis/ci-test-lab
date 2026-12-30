"""Validate the dispatch and a deliberately limited devcontainer.json profile."""

import json
import re
from pathlib import Path


class Rejected(ValueError):
    """A request or configuration is outside the accepted policy."""


REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}\Z")
REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z")
SHA = re.compile(r"[0-9a-fA-F]{40}\Z")
PART = re.compile(r"[A-Za-z0-9_. -]+\Z")
USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?::[A-Za-z0-9_][A-Za-z0-9_.-]*)?\Z")
PROFILE_RUNNER = {"linux": "ubuntu-24.04", "windows": "windows-2022",
                  "macos": "macos-15", "devcontainer": "ubuntu-24.04"}
TESTS = {"pytest", "unittest", "npm", "go", "cargo", "entrypoint"}
EXTENSIONS = {".py", ".sh", ".ps1", ".js", ".mjs", ".cjs"}
JSONC_COMMENTS = re.compile(r'("(?:[^"\\]|\\.)*")|//[^\r\n]*|/\*[\s\S]*?\*/')
JSONC_COMMAS = re.compile(r'("(?:[^"\\]|\\.)*")|,(?=\s*[}\]])')


def unique_pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise Rejected(f"Duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def no_constant(value):
    raise Rejected(f"Non-JSON numeric literal: {value}")


def json_load(raw, jsonc=False):
    if jsonc:
        raw = JSONC_COMMENTS.sub(lambda m: m.group(1) or " ", raw)
        raw = JSONC_COMMAS.sub(lambda m: m.group(1) or "", raw)
    try:
        return json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=no_constant)
    except json.JSONDecodeError as exc:
        raise Rejected(f"Invalid JSON at line {exc.lineno}, column {exc.colno}") from exc


def read_json(path, jsonc=False):
    if path.stat().st_size > 64 * 1024:
        raise Rejected("Configuration exceeds 64 KiB")
    try:
        return json_load(path.read_text(encoding="utf-8-sig"), jsonc)
    except UnicodeError as exc:
        raise Rejected("Configuration must be UTF-8") from exc


def repository(value):
    if not REPO.fullmatch(value):
        raise Rejected("source_repo must be a GitHub.com owner/repo, not a URL")
    name = value.split('/')[1]
    if name in ('.', '..') or name.lower().endswith('.git'):
        raise Rejected("Unsupported repository name")
    return value.lower()


def branch_spec(value):
    if SHA.fullmatch(value):
        return value.lower()
    branch = value.removeprefix("refs/heads/")
    if (not REF.fullmatch(branch) or branch.startswith("refs/") or ".." in branch
            or any(not p or p.startswith('.') or p.endswith(('.', '.lock')) for p in branch.split('/'))):
        raise Rejected("source_ref must be a branch (e.g. feature/test) or a full 40-character commit SHA")
    return "refs/heads/" + branch


def relative(value):
    if not value or value == ".":
        return "."
    parts = value.split('/')
    if (len(value) > 240 or any(not PART.fullmatch(p) or p in (".", "..")
                                or p.endswith((".", " ")) or p.lower() == ".git" for p in parts)):
        raise Rejected(f"Expected a portable repo-relative path, got {value!r}")
    return value


def checked_path(root, value, directory=False):
    path = root
    for piece in relative(value).split('/'):
        if piece == '.':
            continue
        path = path / piece
        if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
            raise Rejected(f"Symlinks/junctions are not allowed in selected paths: {value!r}")
    if not (path.is_dir() if directory else path.is_file()):
        raise Rejected(f"Selected {'directory' if directory else 'file'} does not exist: {value!r}")
    return path


def dispatch(inputs, own_repo, policy):
    repo = repository(inputs.get("source_repo", ""))
    allowed = {(repository(own_repo) if key == "$self" else repository(key)): rule
               for key, rule in policy["repositories"].items()}
    if repo not in allowed:
        raise Rejected(f"Source repository is not allowlisted: {repo}")
    ref = inputs.get("source_ref", "")
    refspec = branch_spec(ref)
    profile = inputs.get("profile") or "linux"
    test = inputs.get("test") or "pytest"
    setup = inputs.get("setup") or "auto"
    if profile not in PROFILE_RUNNER or test not in TESTS or setup not in ("auto", "none", "python-project"):
        raise Rejected("Unknown profile, test adapter, or setup mode")
    if setup == "python-project" and test not in {"pytest", "unittest"}:
        raise Rejected("python-project setup requires pytest or unittest")
    args = json_load(inputs.get("args_json") or "[]")
    if (not isinstance(args, list) or len(args) > 32 or any(not isinstance(a, str) or len(a) > 512
         or any(ord(c) < 32 or ord(c) == 127 or 0xd800 <= ord(c) <= 0xdfff for c in a) for a in args)):
        raise Rejected("args_json must be an array of at most 32 short printable strings")
    if test == "pytest" and any(a.startswith(("--junitxml", "--junit-xml")) for a in args):
        raise Rejected("The runner owns the pytest JUnit output path")
    entrypoint = inputs.get("entrypoint") or ""
    if bool(entrypoint) != (test == "entrypoint"):
        raise Rejected("Provide entrypoint only with test=entrypoint")
    if entrypoint and Path(relative(entrypoint)).suffix.lower() not in EXTENSIONS:
        raise Rejected("Entrypoints must be a .py, .sh, .ps1, .js, .mjs or .cjs file")
    config = inputs.get("devcontainer_config") or ""
    if config and (profile != "devcontainer" or Path(relative(config)).name not in {"devcontainer.json", ".devcontainer.json"}):
        raise Rejected("devcontainer_config must select a devcontainer.json file and use the devcontainer profile")
    return dict(source_repo=repo, requested_ref=ref, refspec=refspec, profile=profile, test=test,
                project_dir=relative(inputs.get("project_dir") or "."), args=args, setup=setup,
                entrypoint=entrypoint, config=config, allow_build=allowed[repo].get("dockerfile") is True)


def devcontainer(project, config_path, allow_build, allowed_images):
    if not config_path:
        defaults = (".devcontainer/devcontainer.json", ".devcontainer.json")
        config_path = next((p for p in defaults if (project / p).exists() or (project / p).is_symlink()), "")
    if not config_path:
        raise Rejected("No devcontainer configuration found. Use a native profile or add .devcontainer/devcontainer.json")
    config_file = checked_path(project, config_path)
    config = read_json(config_file, jsonc=True)
    if not isinstance(config, dict):
        raise Rejected("devcontainer.json must contain an object")
    allowed = {"name", "image", "build", "containerUser", "remoteUser", "customizations", "forwardPorts",
               "portsAttributes", "otherPortsAttributes", "overrideCommand", "updateRemoteUserUID"}
    unknown = sorted(config.keys() - allowed)
    if unknown:
        raise Rejected("Unsupported devcontainer keys: " + ", ".join(unknown))
    if ("image" in config) == ("build" in config):
        raise Rejected("Specify exactly one of image or build in devcontainer.json")
    for key in ("containerUser", "remoteUser"):
        if key in config and (not isinstance(config[key], str) or not USER.fullmatch(config[key])):
            raise Rejected(f"Invalid {key}")
    selected = {"user": config.get("remoteUser", config.get("containerUser", ""))}
    if "image" in config:
        if not isinstance(config["image"], str) or config["image"] not in allowed_images:
            raise Rejected("Devcontainer image is not allowlisted")
        return {**selected, "image": config["image"]}
    if not allow_build:
        raise Rejected("Dockerfile builds are not enabled for this source repository")
    build = config["build"]
    if not isinstance(build, dict) or build.keys() - {"dockerfile", "context"} or "dockerfile" not in build:
        raise Rejected("build supports only dockerfile and optional context")
    # The common '.devcontainer/Dockerfile' with context '..' is allowed. Normalize
    # lexical parent segments first, then independently reject symlink components.
    def resolve(value, directory=False):
        if not isinstance(value, str) or not value or value.startswith('/') or '\\' in value:
            raise Rejected("Build paths must be relative to devcontainer.json")
        parts = list(config_file.parent.relative_to(project).parts)
        for component in value.split('/'):
            if component == "..":
                if not parts:
                    raise Rejected("Build path escapes the project directory")
                parts.pop()
            elif component not in (".", ""):
                relative(component)
                parts.append(component)
        return checked_path(project, '/'.join(parts) or '.', directory)
    return {**selected, "dockerfile": resolve(build["dockerfile"]),
            "context": resolve(build.get("context", "."), directory=True)}
