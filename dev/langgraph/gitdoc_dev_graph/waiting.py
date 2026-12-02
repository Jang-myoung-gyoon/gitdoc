"""Describe the concrete dependencies of a paused GitDoc run."""

import re

from gitdoc_dev_graph.github_release import PACKAGING, REQUIRED, WEB

CHECKS = {
    REQUIRED[0]: "문서 편집 회귀 검사",
    REQUIRED[1]: "데스크톱 업데이터 회귀 검사",
    PACKAGING: "서명된 릴리스 패키지 빌드",
}
NODES = {
    "design_review": "설계에서 요청한 검색·REA 결과 확인",
    "implementation_gate": "배정된 워크트리의 구현과 커밋 완료",
    "release_gate": "검증된 로컬 후보의 GitHub 인계",
    "package_wait": "실패한 로컬 설치 패키지 검증의 재시도",
    "rework_gate": "실패한 검사에 대한 수정 또는 재시도 결정",
}


def dependency(text, urls=()):
    return {"text": text, "urls": list(urls)}


def ci_label(receipt, target, default):
    checks = receipt.get("waiting_checks")
    if checks is None:
        checks = [item["name"] for item in receipt.get("recovery", {}).get("checks", ())]
    checks = checks or default
    action = "실패 원인 수정과 재검사 통과" if receipt.get("recovery", {}).get("checks") else "통과"
    return f"{target} {'·'.join(CHECKS.get(name, name) for name in checks)} {action}"


def receipt_dependency(receipt, values):
    detail = receipt.get("detail", "")
    pr = receipt.get("pull_request") or values.get("release_batch", {}).get("pull_request")
    label = f"PR #{pr}" if pr else "PR"
    sha = receipt.get("merge_sha") or receipt.get("sha")
    revision = f" `{sha[:12]}`" if sha else ""
    urls = receipt.get("urls", ())
    phase = receipt.get("phase")
    parent = receipt.get("parent_pr")
    if not parent and (matched := re.search(r"waiting for parent PR #(\d+)", detail)):
        parent = int(matched[1])
    if parent:
        return dependency(f"선행 PR #{parent}의 main 병합과 병합 후 검사 통과", [f"{WEB}/pull/{parent}"])
    if detail == "GitHub is updating the PR base.":
        return dependency(f"GitHub의 PR 기준 커밋을 현재 main{revision}과 동기화", urls)
    if phase == "wait_main" or detail.startswith("GitHub main checks"):
        return dependency(ci_label(receipt, f"main{revision}", REQUIRED), urls)
    if "does not match the approved GitDoc repository and head" in detail:
        actual = receipt.get("actual_sha")
        target = f"`{actual[:12]}`" if actual else "현재 HEAD"
        return dependency(f"{label}의 {target}를 확인하고 대기열 커밋{revision} 갱신", urls)
    if receipt.get("mergeable_state") == "dirty" or "mergeability: dirty" in detail:
        return dependency(f"{label}의 main 병합 충돌 해소와 새 커밋 검사 통과", urls) | {"repair_pr": pr}
    if detail.startswith("Signed release packaging"):
        return dependency(ci_label(receipt, f"{values.get('release_batch', {}).get('tag', '릴리스')}{revision}",
                                   (PACKAGING,)), urls)
    if phase in {"tag", "publish"}:
        return dependency("검증된 커밋의 릴리스 태그 승인" if phase == "tag" else "검증된 릴리스 자산의 공개 승인", urls)
    if receipt.get("ci_status") == "passed" or "CI: passed" in detail:
        return dependency(f"GitHub에서 {label}의 현재 커밋{revision} 병합 가능 상태 확인", urls)
    if "must be open and ready" in detail:
        return dependency(f"{label}를 열고 검토 준비 상태로 전환", urls)
    if receipt.get("ci_status") or " CI:" in detail or "Batch PR is waiting" in detail:
        return dependency(ci_label(receipt, f"{label}{revision}", REQUIRED), urls)
    return dependency(detail or "선행 작업이 실행 기록에 명시되지 않음", urls)


def waiting_for(values, node_names, kind):
    status = values.get("status")
    if kind == "candidate":
        if not values.get("handoff_ready"):
            return [dependency("이전 후보의 변경 범위를 최신 main 및 열린 PR과 대조한 뒤 인계")]
        return [dependency("배포 워커가 검증된 후보를 받아 GitHub PR 생성 또는 갱신")]
    if kind == "queued":
        return [dependency("이 서버의 실행 슬롯 배정")]
    if kind != "waiting":
        return []
    if status == "awaiting_owner_decision" or "owner_decision" in node_names:
        return [dependency(f"{role} · {item['question']}") for role, item in (values.get("decisions") or {}).items()
                if item.get("question")] or [dependency("현재 작업의 사용자 선택")]
    if status == "maintenance_waiting_for_main_checks":
        return [dependency(ci_label({}, "main", REQUIRED))]
    if receipt := values.get("github_merge") or values.get("github_release"):
        rows = [receipt, *receipt.get("blockers", ())]
        unique = {}
        for row in rows:
            item = receipt_dependency(row, values)
            unique[item["text"]] = item
        return list(unique.values())
    return [dependency(next((label for node, label in NODES.items() if node in node_names),
                            "선행 작업이 실행 기록에 명시되지 않음"))]
