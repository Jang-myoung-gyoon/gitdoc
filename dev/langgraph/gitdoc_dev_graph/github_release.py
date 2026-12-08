"""GitHub batch release commands, limited to the GitDoc repository and approved SHAs."""

import base64
import hashlib
import json
import os
import re
import runpy
import shutil
import subprocess
import tomllib
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NotRequired, TypedDict
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

from gitdoc_dev_graph.worktree import DESKTOP_MANIFEST, LEGACY_DESKTOP_MANIFEST, git, release_branch


OWNER = "Jang-myoung-gyoon"
REPO = f"{OWNER}/gitdoc"
API = "https://api.github.com"
WEB = f"https://github.com/{REPO}"
REGRESSION = "Document editor regression"
LEGACY_UPDATER = "Desktop updater regression"
REQUIRED = (REGRESSION, LEGACY_UPDATER)
PACKAGING = "Release packages"
VERSION = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
SHA = re.compile(r"[0-9a-f]{40}")
MAX_ARCHIVE = 500 * 1024 * 1024
MAX_RUNNER_ATTEMPTS = 4
INSTALLED_TEXT_QA_DIR = "GITDOC_DEV_INSTALLED_TEXT_QA_DIR"
RUNNER_NOT_ACQUIRED = "The job was not acquired by Runner of type hosted"


class FeaturePR(TypedDict):
    pull_request: int
    head_sha: str
    parent_pr: NotRequired[int]
    main_recovery_sha: NotRequired[str]


class ReleaseBatch(TypedDict):
    pull_request: int
    feature_prs: list[int]
    head_sha: str
    tag: str
    notes: str


class ReleaseError(Exception):
    def __init__(self, message, *, owner_decision=False):
        super().__init__(message)
        self.owner_decision = owner_decision


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validated_batch(batch):
    pull = batch.get("pull_request")
    features = batch.get("feature_prs")
    sha, tag, notes = (batch.get(key) for key in ("head_sha", "tag", "notes"))
    if (type(pull) is not int or pull < 1 or not isinstance(features, list)
            or not 2 <= len(features) <= 30 or any(type(x) is not int or x < 1 for x in features)
            or pull in features or len(set(features)) != len(features)
            or not isinstance(sha, str) or not SHA.fullmatch(sha)
            or not isinstance(tag, str) or len(tag) > 48 or not VERSION.fullmatch(tag)
            or not isinstance(notes, str) or not notes.strip() or len(notes) > 20000):
        raise ValueError("A release batch needs an integration PR, two or more feature PRs, exact head SHA, stable tag and notes.")
    return batch


def validated_queue(queue):
    if not isinstance(queue, list) or not 1 <= len(queue) <= 30:
        raise ValueError("The merge queue needs one to thirty feature PRs.")
    seen = set()
    for item in queue:
        if not isinstance(item, dict):
            raise ValueError("Each feature PR needs a number and an exact head SHA.")
        number, sha, parent = (item.get(key) for key in ("pull_request", "head_sha", "parent_pr"))
        if (type(number) is not int or number < 1 or number in seen
                or not isinstance(sha, str) or not SHA.fullmatch(sha)
                or (parent is not None and (type(parent) is not int or parent not in seen))):
            raise ValueError("Feature PRs must be unique and any stack parent must precede its child.")
        replacement = item.get("main_recovery_sha")
        if replacement is not None and (not isinstance(replacement, str) or not SHA.fullmatch(replacement)):
            raise ValueError("A main recovery commit must be an exact SHA.")
        seen.add(number)
    return queue


def batch_fingerprint(batch):
    data = json.dumps(validated_batch(batch), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(data).hexdigest()


def names(tag):
    version = tag[1:]
    return {
        "gitdoc-macos-arm64": (f"GitDoc-{version}-macos-arm64.dmg", "gitdoc-macos-arm64-appcast.xml"),
        "gitdoc-windows-x64": (f"GitDoc-{version}-windows-x64-setup.exe",),
    }


class GitHub:
    def __init__(self, token=None):
        self.token = token
        self.http = build_opener(NoRedirect())

    def request(self, url, method="GET", data=None, headers=None):
        target = urlsplit(url)
        if target.scheme != "https" or target.netloc not in {"api.github.com", "uploads.github.com"}:
            raise ReleaseError("Invalid GitHub API endpoint.")
        args = {"Accept": "application/vnd.github+json", "User-Agent": "GitDoc LangGraph",
                "X-GitHub-Api-Version": "2022-11-28", **(headers or {})}
        if self.token:
            args["Authorization"] = f"Bearer {self.token}"
        if method != "GET" and not self.token:
            raise ReleaseError("GitHub write requires the repository owner.")
        return self.http.open(Request(url, method=method, data=data, headers=args), timeout=120)

    def call(self, path, method="GET", payload=None, *, missing=False, repository=True):
        url = API + (f"/repos/{REPO}" if repository else "") + path
        body = json.dumps(payload).encode() if payload is not None else None
        try:
            with self.request(url, method, body, {"Content-Type": "application/json"}) as response:
                return json.load(response)
        except HTTPError as error:
            if missing and error.code == 404:
                return None
            raise ReleaseError(f"GitHub {method} returned HTTP {error.code}.") from None

    def rerun_failed_jobs(self, run_id):
        url = f"{API}/repos/{REPO}/actions/runs/{run_id}/rerun-failed-jobs"
        try:
            with self.request(url, "POST") as response:
                if response.status != 201:
                    raise ReleaseError(f"GitHub rerun returned HTTP {response.status}.")
                return True
        except HTTPError as error:
            if error.code in {409, 422}:
                return False
            raise ReleaseError(f"GitHub rerun returned HTTP {error.code}.") from None

    def download(self, path, target=None):
        """Follow a single official download redirect without forwarding the owner credential."""
        initial = f"{API}/repos/{REPO}{path}" if path.startswith("/actions/") else f"{WEB}{path}"
        try:
            response = self.request(initial) if initial.startswith(API) else self.http.open(initial, timeout=30)
        except HTTPError as error:
            if error.code not in (301, 302, 303, 307, 308):
                raise ReleaseError(f"GitHub download returned HTTP {error.code}.") from None
            url = error.headers.get("Location", "")
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            if (parsed.scheme != "https" or parsed.username or parsed.password or
                    not (host in {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
                         or host.endswith((".blob.core.windows.net", ".actions.githubusercontent.com")))):
                raise ReleaseError("Unexpected GitHub download redirect.") from None
            response = self.http.open(url, timeout=120)
        with response:
            if target is None:
                data = response.read(256 * 1024 + 1)
                if len(data) > 256 * 1024:
                    raise ReleaseError("Appcast exceeds the verification limit.")
                return data
            with target.open("wb") as out:
                total = 0
                while block := response.read(1024 * 1024):
                    total += len(block)
                    if total > MAX_ARCHIVE:
                        raise ReleaseError("Release artifact exceeds the verification limit.")
                    out.write(block)

    def upload(self, release_id, asset):
        query = urlencode({"name": asset.name})
        with asset.open("rb") as stream:
            url = f"https://uploads.github.com/repos/{REPO}/releases/{release_id}/assets?{query}"
            headers = {"Content-Type": "application/octet-stream", "Content-Length": str(asset.stat().st_size)}
            with self.request(url, "POST", stream, headers) as response:
                return json.load(response)


def owner_client(root):
    remote = git(root, "remote", "get-url", "--push", "origin").stdout.strip()
    if remote.lower().removesuffix(".git") != WEB.lower():
        raise ReleaseError("The checkout is not configured for GitDoc's repository.")
    try:
        credential = subprocess.run(
            ["git", "credential", "fill"], cwd=root, text=True, input=f"url={WEB}.git\n\n",
            capture_output=True, timeout=15, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, check=False,
        )
    except subprocess.TimeoutExpired:
        raise ReleaseError("The repository credential helper timed out.") from None
    fields = dict(line.split("=", 1) for line in credential.stdout.splitlines() if "=" in line)
    if (credential.returncode or fields.get("username") != OWNER or fields.get("host") != "github.com" or
            fields.get("path", "").removesuffix(".git") != REPO or not fields.get("password")):
        raise ReleaseError("GitDoc repository-specific owner authentication is unavailable.")
    client = GitHub(fields["password"])
    if client.call("/user", repository=False).get("login") != OWNER or client.call("").get("full_name") != REPO:
        raise ReleaseError("GitHub did not confirm the GitDoc repository owner.")
    return client


def required_runs(client, sha, event, required, branch=None, pull_request=None, after=""):
    params = {"head_sha": sha, "event": event, "per_page": 100}
    if branch:
        params["branch"] = branch
    rows = client.call("/actions/runs?" + urlencode(params))["workflow_runs"]
    selected = {}
    for row in rows:
        if after and row.get("created_at", "") < after:
            continue
        if pull_request is not None and not any(
                pr["number"] == pull_request and pr["base"]["ref"] == "main"
                for pr in row.get("pull_requests", [])):
            continue
        if row["head_sha"] == sha and row["event"] == event and row["name"] in required:
            selected.setdefault(row["name"], row)
    document = selected.get(REGRESSION)
    if (LEGACY_UPDATER in required and document and document["status"] == "completed"
            and document["conclusion"] == "success"):
        gate = workflow_gate(client, document, ".github/workflows/document-objects.yml", "required-regression")
        if gate is not None:
            required = tuple(name for name in required if name != LEGACY_UPDATER)
            selected.pop(LEGACY_UPDATER, None)
            if gate != "success":
                return "failed", selected
    failed = [n for n, r in selected.items() if r["status"] == "completed" and r["conclusion"] != "success"]
    if failed:
        return "failed", selected
    if any(n not in selected or selected[n]["status"] != "completed" for n in required):
        return "waiting", selected
    return "passed", selected


def workflow_gate(client, run, path, gate):
    """Read the gate job from the exact workflow attempt, never from an older rerun."""
    if run.get("path") != path:
        return None
    run_id, attempt = run["id"], run["run_attempt"]
    jobs = client.call(f"/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    matches = [job for job in jobs if job["name"] == gate]
    if not matches:
        return None
    if len(matches) != 1 or matches[0]["status"] != "completed":
        return "unverified"
    return matches[0]["conclusion"] or "unverified"


def compare(client, old, new):
    return client.call(f"/compare/{old}...{new}")["status"] in {"ahead", "identical"}


def tag_commit(client, tag):
    tag_ref = client.call(f"/git/ref/tags/{tag}", missing=True)
    if not tag_ref:
        return None
    obj = tag_ref["object"]
    if obj["type"] == "tag":
        obj = client.call(f"/git/tags/{obj['sha']}")["object"]
    if obj["type"] != "commit":
        raise ReleaseError("The release tag does not point to a commit.")
    return obj["sha"]


def asset_digest(path):
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def progress(phase, detail, **meta):
    return {"phase": phase, "detail": detail, **meta}


RECOVERY = {
    "pr_ci": "Read the failing job logs. Send the fix to implementation and verification, then wait for checks on the new PR head.",
    "main_ci": "Check the failed jobs. The delivery worker retries confirmed hosted-runner assignment failures. If a job ran and failed, repair it and verify the resulting main checks.",
    "release_package": "Inspect packaging logs. Retry an identified transient job on the same SHA. For a code fix, validate a new batch without moving an existing tag.",
}


def recovery(stage, sha, status, runs):
    if status != "failed":
        return {}
    failed = [{"name": name, "url": run["html_url"], "conclusion": run["conclusion"]}
              for name, run in runs.items()
              if run["status"] == "completed" and run["conclusion"] != "success"]
    return {"recovery": {"stage": stage, "sha": sha, "instruction": RECOVERY[stage], "checks": failed}}


def gate_failed_from_unassigned_jobs(client, run, gate, upstream):
    if (run.get("path") != ".github/workflows/document-objects.yml"
            or gate.get("conclusion") != "failure"
            or [step.get("name") for step in gate.get("steps", []) if step.get("conclusion") == "failure"]
            != ["Verify every selected regression"]
            or type(gate.get("id")) is not int or gate["id"] < 1):
        return False
    log = client.download(f"/actions/jobs/{gate['id']}/logs").decode("utf-8", errors="replace")
    failures = re.findall(
        r"^\S+Z (scope|document-objects|desktop-toolbar|browser-reader|development-graph)"
        r" expected=true result=(?:abandoned|cancelled|failure)$", log, re.MULTILINE)
    if len(failures) != 1:
        return False
    failing_dependency = failures[0]
    return any(
        job.get("name") == failing_dependency or (
            failing_dependency == "document-objects"
            and job.get("name", "").startswith("document-objects ("))
        for job in upstream
    )


def unassigned_hosted_jobs(client, run):
    run_id, attempt = run.get("id"), run.get("run_attempt")
    if type(run_id) is not int or run_id < 1 or type(attempt) is not int or not 1 <= attempt < MAX_RUNNER_ATTEMPTS:
        return False
    result = client.call(f"/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    jobs = result["jobs"]
    if result["total_count"] != len(jobs) or not all(
            job.get("run_id") == run_id and job.get("head_sha") == run["head_sha"]
            and job.get("status") == "completed" for job in jobs):
        return False
    failed = [job for job in jobs if job.get("conclusion") not in {"success", "skipped", "neutral"}]
    gates = [job for job in failed if job.get("name") == "required-regression" and job.get("steps")]
    upstream = [job for job in failed if job not in gates]
    if not upstream or len(gates) > 1:
        return False
    verified = all(
        job.get("conclusion") in {"cancelled", "failure"}
        and job.get("runner_id") in {None, 0} and not job.get("runner_name") and not job.get("steps")
        and type(job.get("id")) is int and job["id"] > 0
        and any(RUNNER_NOT_ACQUIRED in note.get("message", "") for note in
                client.call(f"/check-runs/{job['id']}/annotations?per_page=100"))
        for job in upstream
    )
    return verified and (not gates or gate_failed_from_unassigned_jobs(client, run, gates[0], upstream))


def retry_main_ci(root, receipt, *, enabled):
    problem = receipt.get("recovery", {})
    sha = problem.get("sha", "")
    if not enabled or problem.get("stage") != "main_ci" or not SHA.fullmatch(sha):
        return receipt
    retried = []
    try:
        client = owner_client(root)
        _, runs = required_runs(client, sha, "push", REQUIRED, branch="main")
        for run in runs.values():
            if (run.get("head_branch") != "main" or run["status"] != "completed"
                    or run["conclusion"] not in {"failure", "cancelled"}
                    or not unassigned_hosted_jobs(client, run)):
                continue
            latest = client.call(f"/actions/runs/{run['id']}")
            keys = ("id", "head_sha", "head_branch", "event", "name", "run_attempt", "status", "conclusion")
            if all(latest.get(key) == run[key] for key in keys) and client.rerun_failed_jobs(run["id"]):
                retried.append(run["name"])
    except ReleaseError as error:
        receipt = receipt | {"detail": f"{receipt['detail']} Automatic runner retry: {error}"}
    except (OSError, ValueError, KeyError, TypeError):
        receipt = receipt | {"detail": f"{receipt['detail']} Could not verify the automatic runner retry."}
    if retried:
        return receipt | {"detail": f"{receipt['detail']} Restarted unassigned jobs: {', '.join(retried)}. Waiting for completion.",
                          "recovery": problem | {"retried": retried,
                                                 "instruction": "The runner retry will be checked on the next Actions completion signal."}}
    return receipt


def base_change_time(client, number):
    latest = ""
    for page in range(1, 21):
        events = client.call(f"/issues/{number}/timeline?per_page=100&page={page}")
        for event in events:
            if event.get("event") == "base_ref_changed":
                latest = max(latest, event["created_at"])
        if len(events) < 100:
            return latest
    raise ReleaseError("Could not verify the latest PR retarget event.")


def needs_decision(detail, code, title, facts, question, **meta):
    return progress("wait", detail, **meta, decision={
        "code": code, "title": title, "facts": facts, "question": question,
    })


def inspect_mergeability(client, head, number, state, **meta):
    meta.setdefault("sha", head)
    checks = client.call(f"/commits/{head}/check-runs?per_page=100")["check_runs"]
    if any(check["status"] != "completed" for check in checks):
        return progress("wait", f"PR #{number} has additional GitHub checks in progress.", **meta)
    blocking = []
    for check in checks:
        if check["conclusion"] in ("success", "neutral", "skipped"):
            continue
        blocking.append(f"{check['name']}: {check['conclusion']}")
        if link := check.get("details_url"):
            meta["urls"].append(link)
    detail = f"PR #{number} passed required CI. GitHub mergeability: {state}."
    if blocking:
        detail += " Additional checks: " + ", ".join(blocking[:8]) + "."
    return progress("wait", detail, **meta)


def inspect_feature(client, item, merged):
    number, sha = item["pull_request"], item["head_sha"]
    pull = client.call(f"/pulls/{number}")
    details = {"pull_request": number, "sha": sha, "urls": [f"{WEB}/pull/{number}"]}
    if (pull["base"]["repo"]["full_name"] != REPO or (pull["head"]["repo"] or {}).get("full_name") != REPO
            or pull["head"]["sha"] != sha):
        return needs_decision(
            f"PR #{number} does not match the queued GitDoc repository and head.",
            "head_mismatch", f"PR #{number} 대상 커밋 확인",
            [f"대기열 HEAD: {sha}", f"GitHub HEAD: {pull['head']['sha']}",
             f"GitHub 대상: {pull['base']['repo']['full_name']} / {pull['base']['ref']}"],
            "현재 커밋을 검토해 대기열을 갱신할지, 이 PR을 보류할지 결정해 주세요.", **details)
    base = pull["base"]["ref"]
    if pull["merged"]:
        commit = pull.get("merge_commit_sha")
        if base != "main" or not commit or not compare(client, commit, "main"):
            return progress("wait", f"PR #{number} merge is not present in GitDoc main.", **details)
        status, runs = required_runs(client, commit, "push", REQUIRED, branch="main")
        details["urls"].extend(run["html_url"] for run in runs.values())
        replacement = item.get("main_recovery_sha")
        if (status == "failed" and replacement and replacement != commit
                and replacement == client.call("/branches/main")["commit"]["sha"]
                and compare(client, commit, replacement)):
            recovered, repair_runs = required_runs(client, replacement, "push", REQUIRED, branch="main")
            details["urls"].extend(run["html_url"] for run in repair_runs.values())
            if recovered == "passed":
                return progress("merged", f"PR #{number} is in main and recovery CI passed on {replacement[:12]}.",
                                branch=pull["head"]["ref"], merge_sha=commit,
                                main_recovery_sha=replacement, **details)
        if status != "passed":
            return progress("wait_main", f"PR #{number} merged. Main CI for {commit[:12]} is {status}.",
                            merge_sha=commit, **details, **recovery("main_ci", commit, status, runs))
        return progress("merged", f"PR #{number} is in GitDoc main and its CI passed.",
                        branch=pull["head"]["ref"], merge_sha=commit, **details)
    if pull["state"] != "open":
        return needs_decision(f"PR #{number} was closed without merging.", "pr_closed",
                              f"PR #{number} 병합 범위 확인", ["대기열에 든 PR이 병합 없이 닫혔습니다."],
                              "이 PR을 다시 열어 병합 범위에 유지할지, 이번 작업에서 제외할지 결정해 주세요.", **details)
    if pull.get("draft"):
        return progress("wait", f"PR #{number} is still a draft.", **details)
    parent = item.get("parent_pr")
    if parent is not None and parent not in merged:
        return progress("wait", f"PR #{number} is waiting for parent PR #{parent} in main.", **details)
    if base != "main":
        base_sha = pull["base"]["sha"]
        release_base = base.startswith(("release/", "release-", "codex/release-"))
        known_parent = parent is not None and base == merged[parent]
        if not release_base and SHA.fullmatch(base_sha) and (known_parent or parent is None) and compare(client, base_sha, "main"):
            return progress("retarget_feature", f"PR #{number} can be retargeted from merged base {base} to main.",
                            base=base, base_sha=base_sha, **details)
        if release_base or (parent is not None and not known_parent):
            return needs_decision(f"PR #{number} has an unrecognized base branch ({base}).",
                                  "base_mismatch", f"PR #{number} 대상 브랜치 확인", [f"현재 대상: {base}", f"대상 HEAD: {base_sha}",
                                  "릴리스 브랜치이거나 대기열에 지정된 선행 PR의 브랜치와 다릅니다."],
                                  "대기열의 선행 PR 또는 대상 브랜치를 수정할지, 이 PR을 보류할지 결정해 주세요.",
                                  **details)
        return progress("wait", f"PR #{number} targets {base}, whose current head is not eligible for retargeting.",
                        **details)
    after = base_change_time(client, number) if pull.get("updated_at") else ""
    status, runs = required_runs(client, sha, "pull_request", REQUIRED, pull_request=number, after=after)
    details["urls"].extend(run["html_url"] for run in runs.values())
    mergeable = pull.get("mergeable_state")
    if status == "passed" and mergeable in ("unstable", "blocked"):
        return inspect_mergeability(client, sha, number, mergeable, **details)
    if status != "passed" or mergeable != "clean":
        return progress("wait", f"PR #{number} CI: {status}. GitHub mergeability: {mergeable}.",
                        **details, **recovery("pr_ci", sha, status, runs))
    return progress("merge_feature", f"PR #{number} passed checks and can merge into GitDoc main.",
                    base=base, base_sha=pull["base"]["sha"], **details)


def inspect_queue(client, queue):
    merged, blockers, merge_shas = {}, [], []
    ready = retarget = None
    for item in validated_queue(queue):
        result = inspect_feature(client, item, merged)
        if result["phase"] == "merged":
            merged[item["pull_request"]] = result["branch"]
            merge_shas.append(result["merge_sha"])
        elif result["phase"] in {"wait", "wait_main"}:
            blockers.append(result)
        else:
            if ready is None:
                ready = result
            if result["phase"] == "retarget_feature" and retarget is None:
                retarget = result
    summary = {"merged_prs": list(merged), "merge_shas": merge_shas, "blockers": blockers}
    if awaiting_main := next((item for item in blockers if item["phase"] == "wait_main"), None):
        return (retarget or awaiting_main) | summary
    if ready is not None:
        return ready | summary
    if blockers:
        return blockers[0] | summary
    return progress("features_merged", "All queued feature PRs are present in GitDoc main.", **summary)


def advance_queue(root, queue, expected, *, enabled):
    if not enabled:
        return progress("wait", "GitHub writes are disabled for this server.")
    client = owner_client(root)
    actual = inspect_queue(client, queue)
    keys = ("phase", "pull_request", "sha", "base", "base_sha")
    if (actual["phase"] not in {"retarget_feature", "merge_feature"}
            or any(actual.get(key) != expected.get(key) for key in keys)):
        return actual
    endpoint = f"/pulls/{actual['pull_request']}"
    if actual["phase"] == "retarget_feature":
        client.call(endpoint, "PATCH", {"base": "main"})
        # A base change requires current checks for the PR targeting main.
        return inspect_queue(client, queue)
    if actual["phase"] == "merge_feature":
        result = client.call(f"{endpoint}/merge", "PUT", {"sha": actual["sha"], "merge_method": "merge"})
        if not result["merged"]:
            raise ReleaseError("GitHub did not merge the approved feature PR.")
    return inspect_queue(client, queue)


def github_pages(client, endpoint, **query):
    for page in range(1, 21):
        rows = client.call(endpoint + "?" + urlencode({**query, "per_page": 100, "page": page}))
        yield from rows
        if len(rows) < 100:
            return
    raise ReleaseError("Could not verify the complete GitHub inventory for branch cleanup.")


def release_retention(client):
    heads, branches = set(), set()
    for release in github_pages(client, "/releases"):
        if target := release.get("target_commitish"):
            if SHA.fullmatch(target):
                heads.add(target)
            elif target != "main":
                branches.add(target.removeprefix("refs/heads/"))
        tag = release.get("tag_name")
        if not tag:
            continue
        commit = tag_commit(client, quote(tag, safe=""))
        if commit is None:
            if not release.get("draft"):
                raise ReleaseError("An existing release tag could not be verified.")
            continue
        heads.add(commit)
    return heads, branches


def pull_requests(client, **query):
    return github_pages(client, "/pulls", **query)


def discover_queue(client, features=None):
    scope = set(features) if features is not None else None
    return [{"pull_request": pull["number"], "head_sha": pull["head"]["sha"]}
            for pull in pull_requests(client, state="open", sort="created", direction="asc")
            if not pull.get("draft")
            and (scope is None or pull["number"] in scope)
            and all((pull[side].get("repo") or {}).get("full_name") == REPO for side in ("base", "head"))][:30]


def cleanup_remote_branches(root, client, main, *, release_heads=(), release_branches=(), dry_run=False):
    open_refs = {side["ref"] for pull in pull_requests(client, state="open")
                 for side in (pull["base"], pull["head"]) if (side["repo"] or {}).get("full_name") == REPO}
    protected_refs = {
        line.removeprefix("branch refs/heads/")
        for line in git(root, "worktree", "list", "--porcelain").stdout.splitlines()
        if line.startswith("branch refs/heads/")
    }
    keep = {name.strip() for name in os.environ.get("GITDOC_DEV_KEEP_BRANCHES", "").split(",") if name.strip()}
    removed, retained, visited = [], {}, set()
    history = list(pull_requests(client, state="closed", base="main", sort="updated", direction="desc"))
    for pull in history:
        head = pull["head"]
        name, sha = head["ref"], head["sha"]
        if (name in visited or not name.startswith("codex/") or not pull.get("merged_at")
                or not pull.get("merge_commit_sha") or (head["repo"] or {}).get("full_name") != REPO
                or not SHA.fullmatch(sha)):
            continue
        if git(root, "check-ref-format", f"refs/heads/{name}", check=False).returncode:
            continue
        merge = pull["merge_commit_sha"]
        if not SHA.fullmatch(merge) or any(
                git(root, "merge-base", "--is-ancestor", commit, main, check=False).returncode
                for commit in (sha, merge)):
            continue
        branch = client.call("/branches/" + quote(name, safe=""), missing=True)
        if branch is None:
            continue
        visited.add(name)
        if branch["commit"]["sha"] != sha or branch.get("protected"):
            retained[name] = "branch moved or is protected"
            continue
        if release_branch(name) or name in release_branches or sha in release_heads:
            retained[name] = "linked to an existing release"
            continue
        if name in keep or any(
                label["name"].casefold() == "keep-branch" for label in pull.get("labels", [])):
            retained[name] = "marked to keep"
            continue
        if name in open_refs or name in protected_refs:
            retained[name] = "used by an open PR or local worktree"
            continue
        if dry_run:
            removed.append(name)
            continue
        if client.call("/pulls?" + urlencode({"state": "open", "base": name})) or client.call(
                "/pulls?" + urlencode({"state": "open", "head": f"{OWNER}:{name}"})):
            retained[name] = "used by a newly opened PR"
            continue
        reference = f"refs/heads/{name}"
        # The lease prevents deleting a branch updated since inspection.
        result = subprocess.run(["git", "push", f"--force-with-lease={reference}:{sha}", "origin", f":{reference}"],
                                cwd=root, capture_output=True, text=True, timeout=60, check=False,
                                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        if result.returncode:
            retained[name] = "GitHub refused the exact-head deletion"
        else:
            removed.append(name)
    return {"removed": removed, "retained": retained}


def verify_appcast(data, tag):
    root = ElementTree.fromstring(data)
    ns = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
    filename = names(tag)["gitdoc-macos-arm64"][0]
    for item in root.findall("./channel/item"):
        enclosure = item.find("enclosure")
        if enclosure is None:
            continue
        version = enclosure.get(ns + "shortVersionString") or item.findtext(ns + "shortVersionString")
        if (version == tag[1:] and enclosure.get(ns + "edSignature")
                and enclosure.get("url") == f"{WEB}/releases/download/{tag}/{filename}"):
            return
    raise ReleaseError("Published appcast does not describe the signed macOS installer for this tag.")


def inspect(client, batch):
    pr, tag, head = (batch[key] for key in ("pull_request", "tag", "head_sha"))
    pull = client.call(f"/pulls/{pr}")
    if (pull["base"]["ref"] != "main" or pull["base"]["repo"]["full_name"] != REPO
            or pull["head"]["repo"]["full_name"] != REPO or pull["head"]["sha"] != head or pull.get("draft")):
        raise ReleaseError("The integration PR must match the exact GitDoc head, repository and main base.")
    manifest_query = urlencode({"ref": head})
    manifest = client.call(f"/contents/{DESKTOP_MANIFEST}?{manifest_query}", missing=True)
    if manifest is None:
        manifest = client.call(f"/contents/{LEGACY_DESKTOP_MANIFEST}?{manifest_query}")
    version = tomllib.loads(base64.b64decode(manifest["content"]).decode())["package"]["version"]
    if "v" + version != tag:
        raise ReleaseError("The selected release tag differs from the PR's desktop version.")
    latest = client.call("/releases/latest", missing=True)
    previous = latest["tag_name"] if latest else None
    if previous:
        prior = VERSION.fullmatch(previous)
        target = VERSION.fullmatch(tag)
        if not prior or tuple(map(int, prior.groups())) > tuple(map(int, target.groups())):
            raise ReleaseError("The release tag is older than the latest public stable release.")
    if previous != tag:
        for number in batch["feature_prs"]:
            feature = client.call(f"/pulls/{number}")
            merged = feature.get("merge_commit_sha")
            if (not feature.get("merged") or not merged or feature["base"]["repo"]["full_name"] != REPO
                    or not compare(client, merged, head) or (previous and compare(client, merged, previous))):
                raise ReleaseError(f"Feature PR #{number} is missing from the batch or already released.")
    if not pull["merged"]:
        if pull["state"] != "open":
            raise ReleaseError("The requested release PR was closed without merging.", owner_decision=True)
        if tag_commit(client, tag):
            raise ReleaseError("The requested tag already exists before the batch merge.", owner_decision=True)
        status, runs = required_runs(client, head, "pull_request", REQUIRED, pull_request=pr,
                                     after=base_change_time(client, pr) if pull.get("updated_at") else "")
        mergeable = pull.get("mergeable_state")
        urls = [f"{WEB}/pull/{pr}", *(r["html_url"] for r in runs.values())]
        if status == "passed" and mergeable in ("unstable", "blocked"):
            return inspect_mergeability(client, head, pr, mergeable, pull_request=pr, urls=urls)
        if status != "passed" or mergeable != "clean":
            return progress("wait", f"Batch PR is waiting on review, mergeability or CI ({status}).",
                            sha=head, urls=urls, **recovery("pr_ci", head, status, runs))
        return progress("merge", "The tested GitHub batch PR can merge into main.", sha=head)
    commit = pull["merge_commit_sha"]
    main = client.call("/branches/main")["commit"]["sha"]
    existing = tag_commit(client, tag)
    if existing and existing != commit:
        raise ReleaseError("The existing release tag points to another commit.", owner_decision=True)
    if not compare(client, commit, main):
        raise ReleaseError("The integration commit is absent from GitHub main.")
    status, checks = required_runs(client, commit, "push", REQUIRED, branch="main")
    if status != "passed":
        return progress("wait", f"GitHub main checks for the merge SHA are {status}.",
                        sha=commit, urls=[r["html_url"] for r in checks.values()], **recovery("main_ci", commit, status, checks))
    if not existing:
        if previous == tag:
            raise ReleaseError("The public release tag is missing.")
        return progress("tag", "Approve tagging the exact GitHub main commit for signed builds.", sha=commit)
    status, build = required_runs(client, commit, "push", (PACKAGING,), branch=tag)
    if status != "passed":
        return progress("wait", f"Signed release packaging is {status}.",
                        sha=commit, urls=[r["html_url"] for r in build.values()], **recovery("release_package", commit, status, build))
    if workflow_gate(client, build[PACKAGING], ".github/workflows/release.yml", "release-assets-ready") != "success":
        return progress("wait", "The tag run does not prove that both packages and updater regression passed.",
                        sha=commit, urls=[build[PACKAGING]["html_url"]])
    release = client.call(f"/releases/tags/{tag}", missing=True)
    if release and not release.get("draft"):
        if previous != tag:
            return progress("wait", "GitHub has not marked this release as the latest stable release.")
        expected = {asset for group in names(tag).values() for asset in group}
        actual = {x["name"] for x in release["assets"] if x["state"] == "uploaded"
                  and x["browser_download_url"] == f"{WEB}/releases/download/{tag}/{x['name']}"}
        if release.get("prerelease") or actual != expected:
            raise ReleaseError("Public release assets do not match the approved batch.")
        verify_appcast(client.download(f"/releases/download/{tag}/gitdoc-macos-arm64-appcast.xml"), tag)
        return progress("released", "GitHub main, signed Actions run, public assets and Sparkle feed verified.",
                        sha=commit, url=release["html_url"], urls=[build[PACKAGING]["html_url"]])
    return progress("publish", "Approve publishing the verified run's macOS and Windows assets.", sha=commit,
                    run=build[PACKAGING]["id"], urls=[build[PACKAGING]["html_url"]])


def verified_artifacts(client, tag, run_id, folder):
    groups = names(tag)
    rows = client.call(f"/actions/runs/{run_id}/artifacts?per_page=100")["artifacts"]
    for group, files in groups.items():
        candidates = [row for row in rows if row["name"] == group and not row["expired"]]
        if len(candidates) != 1:
            raise ReleaseError(f"Expected exactly one current Actions artifact named {group}.")
        item = candidates[0]
        archive = folder / (group + ".zip")
        client.download(f"/actions/artifacts/{item['id']}/zip", archive)
        if asset_digest(archive) != item.get("digest"):
            raise ReleaseError(f"Actions artifact digest differs for {group}.")
        with zipfile.ZipFile(archive) as saved:
            for name in files:
                entries = [entry for entry in saved.infolist()
                           if not entry.is_dir() and Path(entry.filename).name == name]
                if len(entries) != 1 or not 0 < entries[0].file_size <= MAX_ARCHIVE:
                    raise ReleaseError(f"Actions artifact does not contain a valid {name}.")
                with saved.open(entries[0]) as source, (folder / name).open("wb") as target:
                    shutil.copyfileobj(source, target)
                yield folder / name


def installed_text_reports(commit):
    directory = os.environ.get(INSTALLED_TEXT_QA_DIR)
    if not directory:
        raise ReleaseError(f"Waiting for installed editor QA reports in {INSTALLED_TEXT_QA_DIR}.")
    folder = Path(directory) / commit
    reports = {platform: folder / f"{platform}.json" for platform in ("macos", "windows")}
    for platform, report in reports.items():
        if not report.is_file():
            raise ReleaseError(f"Waiting for the {platform} installed editor QA report for {commit}.")
    return reports


def verify_installed_text_reports(assets, reports, commit, tag):
    checker = Path(__file__).resolve().parents[3] / "packaging" / "check-installed-text-qa.py"
    check_report = runpy.run_path(str(checker))["check_report"]
    files = {path.name: path for path in assets}
    groups = names(tag)
    for platform, group in (("macos", "gitdoc-macos-arm64"), ("windows", "gitdoc-windows-x64")):
        try:
            check_report(platform, files[groups[group][0]], reports[platform], commit, tag[1:])
        except (OSError, ValueError) as error:
            raise ReleaseError(f"Installed editor QA verification failed for {platform}: {error}") from error


def publish(client, batch, step):
    tag, commit = batch["tag"], step["sha"]
    reports = installed_text_reports(commit)
    with TemporaryDirectory(prefix="gitdoc-verified-release-") as folder:
        assets = list(verified_artifacts(client, tag, step["run"], Path(folder)))
        verify_installed_text_reports(assets, reports, commit, tag)
        feed = Path(folder) / "gitdoc-macos-arm64-appcast.xml"
        if feed.stat().st_size > 256 * 1024:
            raise ReleaseError("Appcast exceeds the verification limit.")
        verify_appcast(feed.read_bytes(), tag)
        release = client.call(f"/releases/tags/{tag}", missing=True)
        if not release:
            release = client.call("/releases", "POST", {"tag_name": tag, "name": f"GitDoc {tag[1:]}",
                                                       "body": batch["notes"], "draft": True,
                                                       "prerelease": False})
        if not release["draft"] or release.get("prerelease"):
            raise ReleaseError("Only the selected stable draft release can be edited.")
        expected = {p.name: asset_digest(p) for p in assets}
        existing = {a["name"]: a for a in release["assets"]}
        if len(existing) != len(release["assets"]) or any(name not in expected or a["state"] != "uploaded" or a.get("digest") != expected[name]
               for name, a in existing.items()):
            raise ReleaseError("Existing draft assets do not match the verified Actions artifacts.")
        for asset in assets:
            if asset.name not in existing:
                result = client.upload(release["id"], asset)
                if result["state"] != "uploaded" or result.get("digest") != expected[asset.name]:
                    raise ReleaseError("GitHub uploaded an asset with an unexpected digest.")
        client.call(f"/releases/{release['id']}", "PATCH", {"draft": False, "make_latest": "true"})


def advance(root, batch, expected, *, enabled):
    if not enabled or os.environ.get("GITDOC_DEV_APPROVED_BATCH_SHA256") != batch_fingerprint(batch):
        return progress("wait", "GitHub writes are not enabled for this exact approved batch.")
    client = owner_client(root)
    actual = inspect(client, batch)
    if any(actual.get(k) != expected.get(k) for k in ("phase", "sha", "run")):
        return actual
    if actual["phase"] == "merge":
        result = client.call(f"/pulls/{batch['pull_request']}/merge", "PUT",
                             {"sha": batch["head_sha"], "merge_method": "merge"})
        if not result["merged"]:
            raise ReleaseError("GitHub did not merge the approved batch.")
    elif actual["phase"] == "tag":
        sha = actual["sha"]
        tag = client.call("/git/tags", "POST", {"tag": batch["tag"], "message": f"GitDoc {batch['tag']}",
                                                "object": sha, "type": "commit"})
        client.call("/git/refs", "POST", {"ref": "refs/tags/" + batch["tag"], "sha": tag["sha"]})
    elif actual["phase"] == "publish":
        publish(client, batch, actual)
    return inspect(client, batch)
