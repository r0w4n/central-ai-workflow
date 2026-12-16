#!/usr/bin/env python3
"""Render a consumer's Central callers from one declarative bootstrap file.

The onboarding guide documents several caller workflows because GitHub needs a
concrete event entry point and permission set per lifecycle stage. Their shared
values (automation identity, approved base, required checks, Central revision)
were repeated in every file. This helper keeps those values in one file and
renders the documented examples idempotently:

  python3 scripts/consumer-config/bootstrap.py \
      --config consumer-bootstrap.json --target /path/to/consumer
  python3 scripts/consumer-config/bootstrap.py \
      --config consumer-bootstrap.json --target /path/to/consumer --write

Without ``--write`` it prints the plan; ``--check`` exits non-zero when a file
would change. It never reads, writes or prints a secret value. Secrets and
native repository protection stay explicit owner actions, which the helper
lists without their values.

The optional ``watchdog_report`` field installs the three delivery-watchdog
callers and registers the consumer in the watchdog's aggregation registry (the
registry is data, not an allowlist). ``--publish-report`` copies one hosted
audit report to that registry-relative path so the aggregate can assess it. Use
``--prune-registry`` to remove the entry again; registry rollback is separate
from reverting the consumer's caller files.

A consumer that installed the lifecycle callers under the reusable workflow's
own name must not keep both sets: the plan reports the known legacy files as
``delete`` and ``--write`` removes them. Unrelated workflow files are never
touched.
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TASK_CALLER = "opencode-ai-task.yml"
REVIEW_CALLER = "adversarial-review.yml"
REQUIRED_SECRETS = ("APP_ID", "APP_PRIVATE_KEY", "OPENCODE_GO_API_KEY")
CENTRAL_REF = r"(r0w4n/central-ai-workflow/\.github/workflows/[A-Za-z0-9_.-]+\.yml)@[^\s]+"
WORKFLOWS = re.compile(
    r"^(?P<indent>\s*)workflows:\s*\[(?P<items>[^\]\n]*)\](?P<rest>[^\n]*)$", re.M)
DECLARED_CHECKS = re.compile(r"^\s*required_checks\b", re.M)
REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA = re.compile(r"^[0-9a-f]{40}$")
FORBIDDEN_KEY = re.compile(r"secret|token|private|password|credential|api[_-]?key", re.I)
SECRET_VALUE = re.compile(r"\$\{\{\s*secrets\.|-----BEGIN|gh[pousr]_|github_pat_|sk-[A-Za-z0-9]")
DEFAULT_BRANCH = "${{ github.event.repository.default_branch }}"
# Consumers previously installed a lifecycle caller under the reusable
# workflow's own name. Rendering the documented consumer name beside it would
# run the same orchestration twice, so a migration reports and removes the
# legacy file. Only these exact names are recognised.
LEGACY_CALLERS = {
    "reconcile-review.yml": "ai-review-reconciliation.yml",
    "sync-ready-prs.yml": "ai-branch-sync.yml",
    "ci-remediation.yml": "ai-ci-remediation.yml",
}

DEFAULTS = {
    "schema": 1,
    "central_revision": "main",
    "review_mode": "bounded",
    "watchdog_report": None,
}
REQUIRED = ("repository", "automation_pr_author", "approved_base",
            "required_checks", "ci_workflow_names")


def caller_sources(review_mode, watchdog=False):
    """Consumer file -> documented Central example for each lifecycle stage."""
    review = "bounded-review.yml" if review_mode == "bounded" else "adversarial-review.yml"
    sources = {
        TASK_CALLER: "generic-opencode-ai-task.yml",
        REVIEW_CALLER: review,
        "ai-review-reconciliation.yml": "reconcile-review.yml",
        "ai-branch-sync.yml": "sync-ready-prs.yml",
        "ai-ci-remediation.yml": "ci-remediation.yml",
    }
    if watchdog:
        sources.update({
            "delivery-watchdog.yml": "delivery-watchdog.yml",
            "delivery-watchdog-observer.yml": "delivery-watchdog-observer.yml",
            "delivery-watchdog-recovery.yml": "delivery-watchdog-recovery.yml",
        })
    return sources


def reject_credentials(value, where="config"):
    """Fail closed if the bootstrap tries to carry a credential value."""
    if isinstance(value, dict):
        for key, item in value.items():
            if FORBIDDEN_KEY.search(str(key)):
                raise ValueError(
                    f"{where}.{key}: credentials are not bootstrap configuration; "
                    "set them as repository secrets")
            reject_credentials(item, f"{where}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            reject_credentials(item, f"{where}[{index}]")
    elif isinstance(value, str) and SECRET_VALUE.search(value):
        raise ValueError(
            f"{where}: looks like a credential value; set it as a repository secret instead")


def load_config(path):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("bootstrap configuration must be one JSON object")
    reject_credentials(config)
    unknown = sorted(set(config) - set(REQUIRED) - set(DEFAULTS))
    if unknown:
        raise ValueError("unknown bootstrap field(s): " + ", ".join(unknown))
    missing = [key for key in REQUIRED if key not in config]
    if missing:
        raise ValueError("missing bootstrap field(s): " + ", ".join(missing))
    merged = {**DEFAULTS, **config}
    if merged["schema"] != 1:
        raise ValueError("unsupported bootstrap schema")
    if not REPOSITORY.fullmatch(merged["repository"]):
        raise ValueError("repository must be owner/name")
    for key in ("automation_pr_author", "approved_base"):
        if not isinstance(merged[key], str) or not merged[key].strip():
            raise ValueError(f"{key} must be a non-empty string")
    if (merged["approved_base"].startswith("${{") and
            merged["approved_base"] != DEFAULT_BRANCH):
        raise ValueError(f"approved_base expression must be {DEFAULT_BRANCH}")
    for key in ("required_checks", "ci_workflow_names"):
        value = merged[key]
        if (not isinstance(value, list) or not value or
                not all(isinstance(item, str) and item.strip() for item in value) or
                len(set(value)) != len(value)):
            raise ValueError(f"{key} must be a non-empty list of unique strings")
    revision = merged["central_revision"]
    if revision != "main" and not SHA.fullmatch(revision):
        raise ValueError("central_revision must be protected main or a full commit SHA")
    if merged["review_mode"] not in ("bounded", "advisory"):
        raise ValueError("review_mode must be bounded or advisory")
    report = merged["watchdog_report"]
    if report is not None:
        path = Path(report)
        if path.is_absolute() or ".." in path.parts or not report.strip():
            raise ValueError("watchdog_report must be a relative path inside the registry root")
    return merged


def substitute(text, pattern, replacement, source, label, required=True):
    updated, count = re.subn(pattern, replacement, text, flags=re.M)
    if required and count == 0:
        raise ValueError(f"{source}: could not apply {label}")
    return updated


def yaml_scalar(value):
    """A YAML-safe double-quoted scalar (JSON string syntax is valid YAML)."""
    return json.dumps(value)


def render_workflows(text, names, source):
    """Replace the CI display-name item with the consumer's workflow names."""
    quoted = [yaml_scalar(name) for name in names]

    def replace(match):
        items = [item.strip() for item in match["items"].split(",") if item.strip()]
        if "CI" not in items:
            return match[0]
        rendered = []
        for item in items:
            rendered.extend(quoted if item == "CI" else [item])
        return (f"{match['indent']}workflows: [{', '.join(rendered)}]"
                f"{match['rest']}")

    text = WORKFLOWS.sub(replace, text)
    for match in WORKFLOWS.finditer(text):
        if "CI" in [item.strip() for item in match["items"].split(",")]:
            raise ValueError(f"{source}: could not apply workflow_run CI display name")
    if re.search(r"^\s*-\s*CI\s*$", text, re.M):
        raise ValueError(f"{source}: could not apply workflow_run CI display name")
    return text


def render(text, config, source):
    """Apply the single-source values to one documented example."""
    author = config["automation_pr_author"]
    base = config["approved_base"]
    # YAML single-quoted style doubles an embedded apostrophe.
    checks = json.dumps(config["required_checks"]).replace("'", "''")
    revision = config["central_revision"]

    text = substitute(text, CENTRAL_REF,
                      lambda match: f"{match[1]}@{revision}", source, "Central revision")
    # The observer caller has no automation identity or check list; the
    # contract tests assert that the lifecycle callers do carry them.
    text = substitute(text, r"^(\s*)automation_pr_author:\s*.*$",
                      lambda match: f"{match[1]}automation_pr_author: {author}",
                      source, "automation_pr_author", required=False)
    text = substitute(text, r"^(\s*)approved_base(_branch)?:\s*.*$",
                      lambda match: f"{match[1]}approved_base{match[2] or ''}: {base}",
                      source, "approved base", required=False)
    text = substitute(text, r"^(\s*)required_checks:\s*.*$",
                      lambda match: f"{match[1]}required_checks: '{checks}'",
                      source, "required_checks",
                      required=bool(DECLARED_CHECKS.search(text)))
    text = substitute(text, r"^(\s*)caller_workflow:\s*.*$",
                      lambda match: f"{match[1]}caller_workflow: {TASK_CALLER}",
                      source, "caller_workflow", required=False)
    text = substitute(text, r"^(\s*)review_router:\s*.*$",
                      lambda match: f"{match[1]}review_router: {REVIEW_CALLER}",
                      source, "review_router", required=False)
    text = substitute(text, r"^(\s*)watchdog_workflow:\s*.*$",
                      lambda match: f"{match[1]}watchdog_workflow: delivery-watchdog.yml",
                      source, "watchdog_workflow", required=False)
    text = substitute(text, r"^(\s*)reconciler_workflow:\s*.*$",
                      lambda match: f"{match[1]}reconciler_workflow: ai-review-reconciliation.yml",
                      source, "reconciler_workflow", required=False)
    text = render_workflows(text, config["ci_workflow_names"], source)
    return text


def rendered(config, examples):
    files = {}
    sources = caller_sources(config["review_mode"],
                             watchdog=bool(config["watchdog_report"]))
    for target, source in sources.items():
        path = Path(examples) / source
        if not path.is_file():
            raise ValueError(f"missing Central example {path}")
        files[Path(".github/workflows") / target] = render(
            path.read_text(encoding="utf-8"), config, str(path))
    return files


def registry_document(path, config, prune=False):
    report = config["watchdog_report"]
    if path is None or (report is None and not prune):
        return None
    path = Path(path)
    if prune and not path.exists():
        return None
    if path.exists():
        document = json.loads(path.read_text(encoding="utf-8"))
    else:
        document = {"schema": 1, "consumers": []}
    if (not isinstance(document, dict) or document.get("schema") != 1 or
            not isinstance(document.get("consumers"), list)):
        raise ValueError(f"{path}: not a schema-1 delivery-watchdog registry")
    consumers = {}
    for entry in document["consumers"]:
        if (not isinstance(entry, dict) or
                not isinstance(entry.get("repository"), str) or
                not entry["repository"]):
            raise ValueError(f"{path}: every registry consumer must be one object with a repository")
        if entry["repository"] in consumers:
            raise ValueError(f"{path}: duplicate registry consumer {entry['repository']}")
        consumers[entry["repository"]] = entry
    if prune:
        if config["repository"] not in consumers:
            return None
        del consumers[config["repository"]]
    else:
        consumers[config["repository"]] = {
            "repository": config["repository"], "report": report}
    return {"schema": 1, "consumers": [consumers[name] for name in sorted(consumers)]}


def report_publication(config, report_file, registry):
    """Publish one audit report at the registry-relative watchdog_report path."""
    report = config["watchdog_report"]
    if report is None:
        raise ValueError("watchdog_report is required to publish a liveness report")
    if registry is None:
        raise ValueError("--publish-report requires --registry")
    source = Path(report_file)
    document = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("repository") != config["repository"]:
        raise ValueError(
            f"{source}: not a delivery-liveness report for {config['repository']}")
    path = Path(registry).parent / report
    content = json.dumps(document, indent=2, sort_keys=True) + "\n"
    current = path.read_text(encoding="utf-8") if path.exists() else None
    state = "unchanged" if current == content else ("update" if current is not None else "create")
    return {"path": path, "state": state, "content": content}


def plan(config, target, examples=ROOT / "examples", registry=None,
         prune_registry=False, publish_report=None):
    """Return (write plan, registry plan) without changing the filesystem."""
    target = Path(target)
    changes = []
    if not prune_registry:
        files = rendered(config, examples)
        for relative, content in files.items():
            path = target / relative
            current = path.read_text(encoding="utf-8") if path.exists() else None
            state = "unchanged" if current == content else ("update" if current is not None else "create")
            changes.append({"path": path, "state": state, "content": content})
        generated = {path.name for path in files}
        for legacy, replacement in sorted(LEGACY_CALLERS.items()):
            path = target / ".github/workflows" / legacy
            if replacement in generated and path.is_file():
                changes.append({"path": path, "state": "delete", "content": None})
        if publish_report is not None:
            changes.append(report_publication(config, publish_report, registry))
    registry_change = None
    if registry is not None:
        document = registry_document(registry, config, prune=prune_registry)
        if document is not None:
            path = Path(registry)
            content = json.dumps(document, indent=2) + "\n"
            current = path.read_text(encoding="utf-8") if path.exists() else None
            state = "unchanged" if current == content else ("update" if current is not None else "create")
            registry_change = {"path": path, "state": state, "content": content}
    return changes, registry_change


def write(changes, registry_change):
    changed = 0
    for change in changes + ([registry_change] if registry_change else []):
        if change["state"] == "unchanged":
            continue
        if change["state"] == "delete":
            change["path"].unlink()
            changed += 1
            continue
        change["path"].parent.mkdir(parents=True, exist_ok=True)
        change["path"].write_text(change["content"], encoding="utf-8")
        changed += 1
    return changed


def owner_actions(config):
    checks = ", ".join(config["required_checks"])
    base = config["approved_base"]
    protected = "the default branch" if base == DEFAULT_BRANCH else base
    lines = [
        "Owner actions (never performed by this helper):",
        "- add repository secrets: " + ", ".join(REQUIRED_SECRETS),
        "- install the automation GitHub App on " + config["repository"],
        f"- protect {protected} with a ruleset requiring: {checks}",
        "- enable Actions read/write permissions and pull-request creation",
    ]
    if config["watchdog_report"]:
        lines.append("- publish a hosted audit report to " + config["watchdog_report"]
                     + " with --publish-report after the delivery-watchdog callers run")
        lines.append("- registering the report path alone does not provide discovery "
                     "or recovery coverage")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", required=True)
    parser.add_argument("--target", required=True, help="consumer checkout to render into")
    parser.add_argument("--examples", default=str(ROOT / "examples"))
    parser.add_argument("--registry", help="delivery-watchdog aggregation registry JSON")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="apply the plan")
    mode.add_argument("--check", action="store_true", help="fail when the plan is not empty")
    parser.add_argument("--prune-registry", action="store_true",
                        help="remove this consumer's entry from --registry instead of adding it")
    parser.add_argument("--publish-report", metavar="PATH",
                        help="copy one delivery-liveness audit report to watchdog_report "
                             "under the --registry root")
    args = parser.parse_args(argv)
    if args.prune_registry and not args.registry:
        parser.error("--prune-registry requires --registry")
    if args.publish_report and not args.registry:
        parser.error("--publish-report requires --registry")
    if args.publish_report and args.prune_registry:
        parser.error("--publish-report cannot be combined with --prune-registry")
    try:
        config = load_config(args.config)
        changes, registry_change = plan(
            config, args.target, args.examples, args.registry, args.prune_registry,
            args.publish_report)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"consumer-bootstrap: {exc}", file=sys.stderr)
        return 1
    rows = changes + ([registry_change] if registry_change else [])
    for row in rows:
        print(f"{row['state']}: {row['path']}")
    pending = [row for row in rows if row["state"] != "unchanged"]
    if args.write:
        changed = write(changes, registry_change)
        print(f"consumer-bootstrap: wrote {changed} file(s)")
    else:
        print(f"consumer-bootstrap: {len(pending)} file(s) would change, "
              f"{len(rows) - len(pending)} unchanged")
    for line in owner_actions(config):
        print(line)
    return 1 if args.check and pending else 0


if __name__ == "__main__":
    sys.exit(main())
