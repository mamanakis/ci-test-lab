# Security model

The public runner executes repository code, test plugins, dependency installers,
and optionally Dockerfiles. Use it only with **approved public repositories and
branches you trust to run code**. It is not a sandbox for hostile submissions,
not a way to run private or controlled work on a public runner, and not a
credential broker. Use only standard GitHub-hosted runners for this design.

- Keep the runner's default branch and `policy.json` under maintainer control.
  Do not give the agent broad write access to the runner repo. The dispatch
  credential stays in the agent's local process, never in repository secrets,
  workflow inputs, or Git.
- The checked-in workflow requests `contents: read` for its own checkout with
  no persisted credential. It fetches the public source anonymously, drops
  `.git` before testing, and does not export its GitHub/ACTIONS context to the
  test child. It does not request OIDC, write permissions, or secrets. Artifact
  upload uses the Actions runtime; it is not a Git push or repository write.
- The policy rejects unknown repositories, unadvertised SHAs, unsafe selection
  paths, unapproved
  image references, and unsupported devcontainer fields before use. No target
  workflows, `.github/actions` or shell strings from dispatch inputs are loaded
  as Actions workflow definitions. The OS-facing execution layer receives an
  argument vector, but the selected tool and the source can execute code by
  design. The workflow convention check is not a YAML security scanner. Enforce
  the action allowlist in GitHub settings and review control-repo edits.
- The Docker profile uses fixed runtime flags, a copied checkout, and no host
  binds. A Dockerfile is still code and can pull dependencies and make network
  requests. The direct-image allowlist does not scan a Dockerfile's base images
  or enforce registry/package egress. The jobs have network access, and test
  output (including reports) is public and not a trust signal on its own.
- Do not put private source, protected data, identifiable credentials, or secret
  URLs in source, test inputs, reports, build context, or logs. Do not point
  this workflow at internal systems. If a repo stops being public or changes
  hands, remove it from `policy.json` and review outstanding runs.

For a suspected credential exposure, revoke the credential first, cancel the
run if active, and review logs and artifacts. Deleting public logs does not undo
disclosure. Report through the runner maintainer's security channel; do not post
credentials or sensitive incident material in public issues.
