"""Merge eligible owner PRs on the completion of their authoritative PR CI."""

from __future__ import annotations

import json
import os
import re
from contextlib import closing
from fnmatch import fnmatchcase
from http import HTTPStatus
from http.client import HTTPSConnection
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

REPO = "/repos/Wohaokunr/yawn_bot"
REPO_ID = 1331658785
OWNER_ID = 157194530  # The owner and Dot's GitHub connector use this same account.
BASE = "main"
AUTHORIZED_AFTER = "2026-12-04T08:21:07Z"
CI = ".github/workflows/ci.yml"
LICENSE = ".github/workflows/license-compliance.yml"
WORKFLOWS = {CI: "CI", LICENSE: "License compliance"}
CI_JOBS = frozenset(
    {
        "Change scope",
        "Repository hygiene",
        "Python lint",
        "Python typecheck",
        "Telegram adapter contract",
        "WebUI quality",
        "Migration check",
        "Plugin smoke",
        "WebUI SPA integration",
        "Fresh checkout clean-install smoke",
        "Docker clean-deploy smoke",
    }
)
PYTHON_FAST = "Python fast tests"
RPG_CORE = "RPG module editor core tests"
RPG_UI = "RPG module editor UI tests"
RPG_PLAYTEST = "RPG playtest regression"
OPTIONAL_CI_JOBS = frozenset({PYTHON_FAST, RPG_CORE, RPG_UI, RPG_PLAYTEST})
LICENSE_JOBS = frozenset(
    {
        "Python runtime license payload",
        "Playwright Chromium runtime licenses",
        "WebUI runtime licenses",
    }
)
LICENSE_PATHS = (
    "Dockerfile",
    "THIRD_PARTY_NOTICES.md",
    "third_party_licenses/*",
    "tools/license_audit.py",
    "pyproject.toml",
    "uv.lock",
    "webui/package.json",
    "webui/package-lock.json",
    "deploy/docker/playwright-version.txt",
    "deploy/docker/playwright-server.Dockerfile",
    LICENSE,
    ".github/workflows/release.yml",
    ".github/workflows/deploy-existing.yml",
)
MANUAL_PREFIXES = (
    ".github/",
    "deploy/",
    "sandbox/",
    "third_party_sources/",
    "third_party_licenses/",
)
MANUAL_FILES = frozenset(
    {
        "alembic.ini",
        "codeowners",
        "compose.yml",
        "compose.yaml",
        ".dockerignore",
        "manifest.in",
        "package.json",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "pnpm-lock.yaml",
        "pyproject.toml",
        "setup.cfg",
        "setup.py",
        "tools/repo_guard.py",
        "tools/repository_content_test.py",
        "tools/license_audit.py",
        "tools/history_secret_audit.py",
        "tests/test_production_deployment_control_plane.py",
        "src/plugins/yawn_core/command_identity.py",
        "src/plugins/yawn_core/yawn_agent/adapters/telegram/private/agent_identity.py",
        "src/plugins/yawn_core/yawn_agent/adapters/telegram/private/text_pilot.py",
        "src/yawn_telegram_adapter.py",
    }
)
MANUAL_NAME = re.compile(
    r"(?:^|[._-])(?:auth|authn|authz|authorization|access|permission|permissions|"
    r"enrollment|secret|secrets|token|tokens|webhook|credentials|production|deploy|"
    r"control_plane)(?=$|[._-])"
)
SHA = re.compile(r"[a-f0-9]{40}")
UTC_TIME = re.compile(r"[0-9]{4}(?:-[0-9]{2}){2}T[0-9]{2}(?::[0-9]{2}){2}Z")
PAGE = 100
Json = dict[str, Any]


class HoldError(Exception):
    """No merge; give a short reason without logging PR-controlled text."""


class ApiError(Exception):
    """An unexpected HTTP response without a potentially sensitive body."""


class GitHub:
    def __init__(self, token: str) -> None:
        self.token = token

    def get(self, endpoint: str, **params: str | int) -> Any:
        query = urlencode(params)
        return self.request("GET", endpoint + (f"?{query}" if query else ""))

    def request(self, method: str, endpoint: str, body: Json | None = None) -> Any:
        # Fixed API host and no redirect/follow-up request carrying this token.
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "User-Agent": "yawn-bot-ci-merge",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        data = json.dumps(body).encode() if body is not None else None
        with closing(HTTPSConnection("api.github.com", timeout=10)) as connection:
            connection.request(method, REPO + endpoint, body=data, headers=headers)
            response = connection.getresponse()
            if method == "PUT" and response.status in {
                HTTPStatus.METHOD_NOT_ALLOWED,
                HTTPStatus.CONFLICT,
            }:
                msg = "GitHub declined the ordinary merge (policy or head changed)."
                raise HoldError(msg)
            if response.status != HTTPStatus.OK:
                raise ApiError(response.status)
            return json.load(response)


def _require(condition: object, reason: str) -> None:
    if not condition:
        raise HoldError(reason)


def _workflow(run: Json) -> str:
    return run.get("path", "").partition("@")[0]


def _valid_id(value: object) -> bool:
    return type(value) is int and value > 0


def _run_link(run: Json, head: str) -> Json:
    links = run.get("pull_requests")
    _require(
        run.get("event") == "pull_request"
        and all(_valid_id(run.get(key)) for key in ("id", "run_number", "run_attempt"))
        and run.get("head_sha") == head
        and (run.get("repository") or {}).get("id") == REPO_ID
        and (run.get("head_repository") or {}).get("id") == REPO_ID
        and (run.get("actor") or {}).get("id") == OWNER_ID
        and isinstance(links, list)
        and len(links) == 1,
        "No unambiguous owner pull request in the workflow run.",
    )
    (link,) = links
    _require(
        _valid_id(link.get("number"))
        and link["head"]["repo"]["id"] == REPO_ID
        and link["head"]["sha"] == head
        and link["head"]["ref"] == run.get("head_branch")
        and link["base"]["repo"]["id"] == REPO_ID
        and link["base"]["ref"] == BASE,
        "The workflow run does not identify this same-repository main PR.",
    )
    return link


def _check_pr(pr: Json, link: Json, head: str) -> None:
    created = pr.get("created_at") or ""
    _require(
        pr.get("number") == link["number"]
        and (pr.get("user") or {}).get("id") == OWNER_ID
        and UTC_TIME.fullmatch(created)
        and created > AUTHORIZED_AFTER
        and pr.get("state") == "open"
        and pr.get("draft") is False
        and pr.get("merged") is False
        and pr["head"]["repo"]["id"] == REPO_ID
        and pr["head"]["sha"] == head
        and pr["head"]["ref"] == link["head"]["ref"]
        and pr["base"]["repo"]["id"] == REPO_ID
        and pr["base"]["ref"] == BASE
        and pr.get("mergeable") is True
        and pr.get("mergeable_state") == "clean",
        "The PR is not a current, clean, authorized owner PR.",
    )
    _require_same_base(link, pr)


def _require_same_base(link: Json, pr: Json) -> None:
    # Never treat absent metadata as evidence of the base tested by checkout.
    linked_base = link["base"].get("sha")
    if isinstance(linked_base, str) and SHA.fullmatch(linked_base):
        _require(linked_base == pr["base"].get("sha"), "The PR base has advanced.")


def _current_main_sha(api: GitHub) -> str:
    reference = api.get(f"/git/ref/heads/{BASE}")
    target = reference.get("object")
    sha = target.get("sha") if isinstance(target, dict) else None
    if not (
        reference.get("ref") == f"refs/heads/{BASE}"
        and isinstance(target, dict)
        and target.get("type") == "commit"
        and isinstance(sha, str)
        and SHA.fullmatch(sha)
    ):
        msg = "The current main reference could not be verified."
        raise HoldError(msg)
    return sha


def _needs_manual_review(path: str) -> bool:
    path = path.casefold()
    *directories, name = path.split("/")
    return (
        path.startswith(MANUAL_PREFIXES)
        or path in MANUAL_FILES
        or path.startswith(
            "src/plugins/yawn_core/yawn_agent/adapters/telegram/private/pilot_"
        )
        or name in MANUAL_FILES
        or any(part in {"migration", "migrations", "alembic"} for part in directories)
        or any(part in {"auth", "permissions", "security"} for part in directories)
        or name.startswith(
            (
                ".env",
                ".git",
                ".npmrc",
                ".yarnrc",
                "dockerfile",
                "compose.",
                "telegram_private_pilot_",
            )
        )
        or name.endswith((".lock", ".lockb", ".dockerfile", ".pem", ".key", ".tf"))
        or fnmatchcase(name, "requirements*.txt")
        or MANUAL_NAME.search(name) is not None
    )


def _paths(api: GitHub, pr_url: str, pr: Json) -> set[str]:
    files = api.get(f"{pr_url}/files", per_page=PAGE)
    _require(
        0 < len(files) == pr.get("changed_files") <= PAGE, "Incomplete PR file list."
    )
    # A rename away from a protected path is still a change to it.
    return {
        item[key]
        for item in files
        for key in ("filename", "previous_filename")
        if key in item
    }


def _ci_optional_required(paths: set[str]) -> set[str]:
    required: set[str] = set()
    for path in paths:
        if path in {
            "pyproject.toml",
            "uv.lock",
            CI,
            "src/plugins/yawn_core/yawn_rpg/charsheet.py",
            "src/plugins/yawn_core/yawn_rpg/dice.py",
            "src/plugins/yawn_core/yawn_rpg/module_schema.py",
        } or path.startswith("src/plugins/yawn_core/yawn_rpg/modules/"):
            required.update(OPTIONAL_CI_JOBS)
        elif path.startswith("tools/rpg_module_editor/"):
            required.update({RPG_CORE, RPG_UI, RPG_PLAYTEST})
        elif path.startswith("tools/rpg_playtest/"):
            required.add(RPG_PLAYTEST)
        elif path.startswith(
            ("src/", "sandbox/", "tests/", "data/nonebot_plugin_orm/migrations/")
        ) or (path == ".env.example" or path.endswith(".py")):
            required.add(PYTHON_FAST)
    return required


def _page(response: Json, key: str) -> list[Json]:
    rows = response[key]
    _require(
        len(rows) == response.get("total_count") <= PAGE, "Incomplete GitHub result."
    )
    return rows


def _latest_runs(
    api: GitHub, trigger: Json, head: str, pr: Json, paths: set[str]
) -> dict[str, Json]:
    runs = _page(
        api.get("/actions/runs", event="pull_request", head_sha=head, per_page=PAGE),
        "workflow_runs",
    )
    latest: dict[str, Json] = {}
    for run in runs:
        linked = _run_link(run, head)
        if linked["number"] != pr["number"]:
            continue
        path = _workflow(run)
        _require(
            path in WORKFLOWS and run.get("name") == WORKFLOWS[path],
            "Another PR workflow requires normal review.",
        )
        if path not in latest or run["run_number"] > latest[path]["run_number"]:
            latest[path] = run
    required = {CI}
    if any(fnmatchcase(path, pattern) for path in paths for pattern in LICENSE_PATHS):
        required.add(LICENSE)
    _require(required.issubset(latest), "A required PR workflow has not completed.")
    seen = latest.get(_workflow(trigger), {})
    _require(
        (seen.get("id"), seen.get("run_attempt"))
        == (trigger["id"], trigger["run_attempt"]),
        "This workflow completion is stale.",
    )
    _require(
        all(
            run["status"] == "completed" and run["conclusion"] == "success"
            for run in latest.values()
        ),
        "A current PR workflow is not successful.",
    )
    for run in latest.values():
        _require_same_base(run["pull_requests"][0], pr)
    return latest


def _verify_jobs(
    api: GitHub,
    run: Json,
    required: frozenset[str],
    conditional: frozenset[str] = frozenset(),
) -> None:
    jobs = _page(
        api.get(f"/actions/runs/{run['id']}/jobs", filter="latest", per_page=PAGE),
        "jobs",
    )
    names = {job["name"] for job in jobs}
    _require(
        len(jobs) == len(names) and required | conditional == names,
        "The required CI jobs could not all be verified.",
    )
    for job in jobs:
        _require(
            job["run_id"] == run["id"]
            and job["status"] == "completed"
            and (
                job["conclusion"] == "success"
                or (job["name"] in conditional and job["conclusion"] == "skipped")
            ),
            "A required job failed or was unexpectedly skipped.",
        )


def _verify_reviews(api: GitHub, pr_url: str) -> None:
    reviews = api.get(f"{pr_url}/reviews", per_page=PAGE)
    _require(len(reviews) < PAGE, "Incomplete review history.")
    decisions: dict[int, str] = {}
    # GitHub returns this list chronologically. Comments do not end a
    # reviewer's change request, and a dismissed review is no longer active.
    for row in reviews:
        if row["state"] in {"APPROVED", "CHANGES_REQUESTED"}:
            decisions[row["user"]["id"]] = row["state"]
    _require(
        "CHANGES_REQUESTED" not in decisions.values(),
        "A reviewer has requested changes.",
    )


def merge_after_ci(api: GitHub, event: Json) -> int:
    trigger = event["workflow_run"]
    flow = _workflow(trigger)
    head = trigger.get("head_sha") or ""
    repo = event["repository"]
    _require(
        event.get("action") == "completed"
        and repo.get("id") == REPO_ID
        and repo.get("default_branch") == BASE
        and SHA.fullmatch(head)
        and trigger.get("status") == "completed"
        and trigger.get("conclusion") == "success"
        and flow in WORKFLOWS
        and WORKFLOWS[flow] == trigger.get("name"),
        "Not a successful supported workflow completion.",
    )
    link = _run_link(trigger, head)
    number = link["number"]
    pr_url = f"/pulls/{number}"
    pr = api.get(pr_url)
    _check_pr(pr, link, head)
    main_sha = _current_main_sha(api)
    _require(
        pr["base"].get("sha") == main_sha,
        "The PR base snapshot does not match current main.",
    )
    paths = _paths(api, pr_url, pr)
    _require(
        not any(_needs_manual_review(path) for path in paths),
        "This PR needs normal review.",
    )
    latest = _latest_runs(api, trigger, head, pr, paths)
    required = frozenset(_ci_optional_required(paths))
    _verify_jobs(api, latest[CI], CI_JOBS | required, OPTIONAL_CI_JOBS - required)
    if LICENSE in latest:
        _verify_jobs(api, latest[LICENSE], LICENSE_JOBS)
    status = api.get(f"/commits/{head}/status")
    _require(
        status.get("sha") == head
        and (status.get("total_count") == 0 or status.get("state") == "success"),
        "The head commit has a failing or pending combined status.",
    )
    _verify_reviews(api, pr_url)
    current = api.get(pr_url)
    _check_pr(current, link, head)
    _require(current["base"].get("sha") == main_sha, "The PR base has advanced.")
    _require(
        _current_main_sha(api) == main_sha, "The tip of main moved during verification."
    )
    result = api.request(
        "PUT", f"{pr_url}/merge", {"sha": head, "merge_method": "merge"}
    )
    _require(result.get("merged") is True, "GitHub did not confirm the merge.")
    return number


def main() -> None:
    api = GitHub(os.environ["GH_TOKEN"])
    with Path(os.environ["GITHUB_EVENT_PATH"]).open(encoding="utf-8") as stream:
        event = json.load(stream)
    try:
        number = merge_after_ci(api, event)
    except HoldError as exc:
        print(f"No merge: {exc}")  # noqa: T201 - workflow log
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        message = "No merge: incomplete or unexpected GitHub data."
        raise SystemExit(message) from None
    except ApiError as exc:
        message = f"GitHub API returned HTTP {exc.args[0]}; check before retrying."
        raise SystemExit(message) from None
    else:
        print(f"Merged PR #{number} at its verified head.")  # noqa: T201 - workflow log


if __name__ == "__main__":
    main()
