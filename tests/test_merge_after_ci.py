"""Exercise the privileged merge policy against synthetic GitHub responses."""

from __future__ import annotations

import runpy
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml

GITHUB = Path(__file__).resolve().parents[1] / ".github"
WORKFLOWS = GITHUB / "workflows"
FLOW = runpy.run_path(str(GITHUB / "scripts" / "merge_after_ci.py"))
CI = FLOW["CI"]
LICENSE = FLOW["LICENSE"]
HEAD, BASE = "c" * 40, "b" * 40
REPO, OWNER = {"id": 1331658785}, {"id": 157194530}
PR_NUMBER = 41
PR = f"/pulls/{PR_NUMBER}"
MAIN_REF = "/git/ref/heads/main"


def _run(workflow: str, number: int) -> dict[str, Any]:
    return {
        "id": number,
        "run_number": number,
        "run_attempt": 1,
        "name": FLOW["WORKFLOWS"][workflow],
        "path": f"{workflow}@refs/heads/main",
        "head_sha": HEAD,
        "head_branch": "dot/example",
        "repository": REPO,
        "head_repository": REPO,
        "actor": OWNER,
        "event": "pull_request",
        "status": "completed",
        "conclusion": "success",
        "pull_requests": [
            {
                "number": PR_NUMBER,
                "head": {"sha": HEAD, "repo": REPO, "ref": "dot/example"},
                "base": {"sha": BASE, "repo": REPO, "ref": "main"},
            }
        ],
    }


def _jobs(
    run: dict[str, Any], necessary: set[str], optional: set[str] | None = None
) -> list[dict[str, Any]]:
    return [
        {"name": name, "run_id": run["id"], "status": "completed", "conclusion": result}
        for names, result in [(necessary, "success"), (optional or set(), "skipped")]
        for name in sorted(names)
    ]


def _page(key: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {key: rows, "total_count": len(rows)}


class _Api:
    def __init__(self) -> None:
        run = _run(CI, 21)
        self.event = {
            "action": "completed",
            "repository": {**REPO, "default_branch": "main"},
            "workflow_run": deepcopy(run),
        }
        self.responses = {
            PR: {
                **deepcopy(run["pull_requests"][0]),
                "created_at": "2026-12-07T02:00:00Z",
                "user": OWNER,
                "state": "open",
                "merged": False,
                "draft": False,
                "mergeable": True,
                "mergeable_state": "clean",
                "changed_files": 1,
            },
            MAIN_REF: {
                "ref": "refs/heads/main",
                "object": {"type": "commit", "sha": BASE},
            },
            f"{PR}/files": [{"filename": "docs/user-guide.md"}],
            "/actions/runs": _page("workflow_runs", [run]),
            "/actions/runs/21/jobs": _page(
                "jobs", _jobs(run, FLOW["CI_JOBS"], FLOW["OPTIONAL_CI_JOBS"])
            ),
            f"/commits/{HEAD}/status": {
                "sha": HEAD,
                "total_count": 0,
                "state": "pending",
            },
            f"{PR}/reviews": [],
        }
        self.attempts: list[tuple[str, str, dict[str, Any]]] = []
        self.requests: list[tuple[str, dict[str, str | int]]] = []

    def get(self, endpoint: str, **params: str | int) -> Any:
        self.requests.append((endpoint, params))
        return self.responses[endpoint]

    def request(self, method: str, endpoint: str, body: dict[str, Any]) -> Any:
        self.attempts.append((method, endpoint, body))
        return {"merged": True}


def test_exact_head_is_merged_once_with_optional_docs_jobs_skipped() -> None:
    api = _Api()
    assert FLOW["merge_after_ci"](api, api.event) == PR_NUMBER
    assert api.attempts == [
        ("PUT", f"{PR}/merge", {"sha": HEAD, "merge_method": "merge"})
    ]
    assert (
        "/actions/runs",
        {"event": "pull_request", "head_sha": HEAD, "per_page": 100},
    ) in api.requests
    assert api.requests[:2] == [(PR, {}), (MAIN_REF, {})]
    assert api.requests[-1] == (MAIN_REF, {})


def test_cached_pr_base_cannot_override_the_real_main_reference() -> None:
    api = _Api()
    # PR metadata and CI both still report BASE, but main has already moved.
    api.responses[MAIN_REF]["object"]["sha"] = "a" * 40
    with pytest.raises(FLOW["HoldError"], match="PR base snapshot"):
        FLOW["merge_after_ci"](api, api.event)
    assert api.requests == [(PR, {}), (MAIN_REF, {})]
    assert not api.attempts


def test_main_advancing_during_verification_prevents_the_merge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _Api()
    get = api.get

    def get_after_change(endpoint: str, **params: str | int) -> Any:
        result = get(endpoint, **params)
        if endpoint == MAIN_REF and api.requests.count((MAIN_REF, {})) > 1:
            return {
                "ref": "refs/heads/main",
                "object": {"type": "commit", "sha": "a" * 40},
            }
        return result

    monkeypatch.setattr(api, "get", get_after_change)
    with pytest.raises(FLOW["HoldError"], match="main moved during verification"):
        FLOW["merge_after_ci"](api, api.event)
    assert api.requests[-1] == (MAIN_REF, {})
    assert not api.attempts


@pytest.mark.parametrize(
    "ref",
    [
        {"ref": "refs/heads/other", "object": {"type": "commit", "sha": BASE}},
        {"ref": "refs/heads/main", "object": {"type": "tag", "sha": BASE}},
        {"ref": "refs/heads/main", "object": {"type": "commit", "sha": "not-a-sha"}},
        {"ref": "refs/heads/main", "object": None},
    ],
)
def test_wrong_or_incomplete_main_reference_stops_before_merge(
    ref: dict[str, Any],
) -> None:
    api = _Api()
    api.responses[MAIN_REF] = ref
    with pytest.raises(FLOW["HoldError"], match="current main reference"):
        FLOW["merge_after_ci"](api, api.event)
    assert not api.attempts


@pytest.mark.parametrize("trigger", ["CI", "License compliance"])
def test_notice_change_needs_both_current_workflows(trigger: str) -> None:
    api = _Api()
    api.responses[f"{PR}/files"] = [{"filename": "THIRD_PARTY_NOTICES.md"}]
    with pytest.raises(FLOW["HoldError"], match="required PR workflow"):
        FLOW["merge_after_ci"](api, api.event)
    license_run = _run(LICENSE, 22)
    ci_run = api.responses["/actions/runs"]["workflow_runs"][0]
    api.responses["/actions/runs"] = _page("workflow_runs", [ci_run, license_run])
    api.responses["/actions/runs/22/jobs"] = _page(
        "jobs", _jobs(license_run, FLOW["LICENSE_JOBS"])
    )
    if trigger == "License compliance":
        api.event["workflow_run"] = deepcopy(license_run)
    assert FLOW["merge_after_ci"](api, api.event) == PR_NUMBER
    assert len(api.attempts) == 1


def test_license_trigger_cannot_reuse_a_ci_run_associated_with_an_older_base() -> None:
    api = _Api()
    api.responses[f"{PR}/files"] = [{"filename": "THIRD_PARTY_NOTICES.md"}]
    ci_run = api.responses["/actions/runs"]["workflow_runs"][0]
    ci_run["pull_requests"][0]["base"]["sha"] = "a" * 40
    license_run = _run(LICENSE, 22)
    api.event["workflow_run"] = deepcopy(license_run)
    api.responses["/actions/runs"] = _page("workflow_runs", [ci_run, license_run])
    with pytest.raises(FLOW["HoldError"], match="base has advanced"):
        FLOW["merge_after_ci"](api, api.event)
    assert not api.attempts


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("head_sha", "not-a-sha"),
        ("event", "push"),
        ("conclusion", "failure"),
        ("head_repository", {"id": 42}),
        ("actor", {"id": 42}),
        ("pull_requests", []),
        ("pull_requests", [{}, {}]),
        ("id", "21/jobs"),
    ],
)
def test_bad_trigger_is_ignored_without_api_reads(field: str, value: object) -> None:
    api = _Api()
    api.event["workflow_run"][field] = value
    with pytest.raises(FLOW["HoldError"]):
        FLOW["merge_after_ci"](api, api.event)
    assert not api.requests and not api.attempts


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("created_at", "2026-12-04T08:21:07Z"),
        ("draft", True),
        ("state", "closed"),
        ("user", {"id": 42}),
        ("mergeable_state", "blocked"),
        ("head", {"sha": "a" * 40, "repo": REPO, "ref": "dot/example"}),
        ("base", {"sha": "a" * 40, "repo": REPO, "ref": "main"}),
    ],
)
def test_pr_is_rechecked_not_trusted_from_event(field: str, value: object) -> None:
    api = _Api()
    api.responses[PR][field] = value
    with pytest.raises(FLOW["HoldError"]):
        FLOW["merge_after_ci"](api, api.event)
    assert not api.attempts


@pytest.mark.parametrize(
    "old_path",
    [
        ".github/workflows/merge-after-ci.yml",
        "deploy/docker/telegram-media.Dockerfile",
        "webui/package-lock.json",
        "src/plugins/yawn_core/migrations/deleted.py",
        "src/plugins/yawn_core/yawn_agent/adapters/telegram/private/pilot_gate.py",
        "tests/test_production_deployment_control_plane.py",
    ],
)
def test_renaming_manual_path_does_not_evade_review(old_path: str) -> None:
    api = _Api()
    api.responses[f"{PR}/files"][0]["previous_filename"] = old_path
    with pytest.raises(FLOW["HoldError"], match="normal review"):
        FLOW["merge_after_ci"](api, api.event)
    assert not api.attempts


def test_python_changes_cannot_have_a_skipped_fast_suite() -> None:
    api = _Api()
    api.responses[f"{PR}/files"] = [{"filename": "src/plugins/normal_feature.py"}]
    with pytest.raises(FLOW["HoldError"], match="unexpectedly skipped"):
        FLOW["merge_after_ci"](api, api.event)
    assert not api.attempts


@pytest.mark.parametrize("condition", ["missing job", "review", "status", "rerun"])
def test_all_checks_hold_failed_or_incomplete_evidence(condition: str) -> None:
    api = _Api()
    if condition == "missing job":
        jobs = api.responses["/actions/runs/21/jobs"]["jobs"]
        api.responses["/actions/runs/21/jobs"] = _page("jobs", jobs[1:])
    elif condition == "review":
        api.responses[f"{PR}/reviews"] = [
            {"user": OWNER, "state": "CHANGES_REQUESTED"},
            {"user": OWNER, "state": "COMMENTED"},
        ]
    elif condition == "status":
        api.responses[f"/commits/{HEAD}/status"]["total_count"] = 1
    else:
        api.responses["/actions/runs"]["workflow_runs"][0].update(
            run_attempt=2, status="in_progress", conclusion=None
        )
    with pytest.raises(FLOW["HoldError"]):
        FLOW["merge_after_ci"](api, api.event)
    assert not api.attempts


def _workflow(name: str) -> Any:
    return yaml.load(
        (WORKFLOWS / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )


def test_dot_work_branches_keep_pr_ci_without_duplicate_push_ci() -> None:
    events = _workflow("ci.yml")["on"]
    assert events["push"] == {"branches": ["**", "!dot/**"]}
    assert events["pull_request"] == ""
    assert events["workflow_call"] == ""


def test_policy_matches_current_workflow_names_and_paths() -> None:
    ci = _workflow("ci.yml")
    license_check = _workflow("license-compliance.yml")
    assert {job["name"] for job in ci["jobs"].values()} == FLOW["CI_JOBS"] | FLOW[
        "OPTIONAL_CI_JOBS"
    ]
    assert {job["name"] for job in license_check["jobs"].values()} == FLOW[
        "LICENSE_JOBS"
    ]
    assert {
        path.replace("**", "*") for path in license_check["on"]["pull_request"]["paths"]
    } == set(FLOW["LICENSE_PATHS"])
    merge = _workflow("merge-after-ci.yml")
    assert merge["on"] == {
        "workflow_run": {
            "workflows": ["CI", "License compliance"],
            "types": ["completed"],
        }
    }
    checkout = merge["jobs"]["merge"]["steps"][0]
    assert checkout["with"]["ref"] == "${{ github.workflow_sha }}"
    assert checkout["with"]["persist-credentials"] == "false"
