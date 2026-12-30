"""A house-style regression check; Actions settings enforce the real allowlist."""
import re
from pathlib import Path

ALLOWED = {
    "actions/checkout@de0fac2e4500dabe0009e67214ff5f5447ce83dd",
    "actions/setup-python@a309ff8b426b58ec0e2a45f0f869d46889d02405",
    "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9",
}


def errors(text):
    # Repo workflows use block YAML and unquoted keys only. This is a tripwire
    # for ordinary edits, not a parser or a security control for submitted YAML.
    for number, line in enumerate(text.splitlines(), 1):
        value = line.strip()
        if not value or value.startswith('#'):
            continue
        use = re.match(r"(?:-\s+)?uses\s*:\s*(\S+)", value)
        if use and use.group(1) not in ALLOWED:
            yield f"line {number}: not an approved SHA-pinned action: {use.group(1)}"
        if re.match(r"[\w-]+\s*:\s*(write|write-all)\b", value) or re.match(r"secrets\s*:", value):
            yield f"line {number}: write scopes and secret forwarding are not allowed"
        if re.search(r"\$\{\{\s*secrets\.", value) or re.match(r"(?:pull_request_target|workflow_run)\s*:", value):
            yield f"line {number}: secret references and privileged workflow triggers are not allowed"
        if re.match(r"(?:-\s+)?run:\s*.*\$\{\{", value):
            yield f"line {number}: do not interpolate expressions into inline run commands"


def main():
    directory = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    failures = [f"{file.name}: {message}" for file in sorted(directory.iterdir())
                if file.suffix in {".yml", ".yaml"}
                for message in errors(file.read_text(encoding="utf-8"))]
    if failures:
        print("\n".join(failures))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
