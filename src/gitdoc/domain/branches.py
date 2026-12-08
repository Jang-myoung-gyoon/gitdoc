"""Rules for branch names, merge bases and independent branch histories."""


def validate_name(name):
    if not (1 <= len(name) <= 50 and name[0].isalnum()
            and all(char.isalnum() or char in "-_." for char in name)):
        raise ValueError("브랜치 이름은 글자나 숫자로 시작하는 1~50자여야 합니다. -, _, .도 사용할 수 있습니다.")


def merge_bases(left_ids, right_ids, parents):
    shared = left_ids & right_ids
    ancestors = {parent for row in parents if row["id"] in shared
                 for parent in (row["base_id"], row["merge_parent_id"]) if parent in shared}
    return shared - ancestors


def merge_status(left, right, common, left_ids, right_ids, *, unique_base):
    if right["id"] in left_ids:
        return "merged"
    if left["id"] in right_ids:
        return "source"
    if right["sha256"] == left["sha256"]:
        return "target"
    if unique_base:
        if left["sha256"] == common["sha256"]:
            return "source"
        if right["sha256"] == common["sha256"]:
            return "target"
    return "conflict"


def split_history(branch, rows, *, has_dependent_branch):
    versions = {row["id"]: row for row in rows}
    own = {row["id"] for row in rows if row["branch_id"] == branch["id"]}
    if any(versions[item]["status"] == "pending" for item in own):
        raise ValueError("검토 대기 중인 수정안을 먼저 승인하거나 반려하세요.")
    if has_dependent_branch or any(
            row["id"] not in own and any(row[field] in own for field in ("base_id", "merge_parent_id", "restored_from"))
            for row in rows):
        raise ValueError("다른 브랜치에서 이 브랜치의 버전을 사용하고 있어 분리할 수 없습니다.")

    history = []
    seen = set()
    cursor = branch["head_id"]
    while cursor in versions and cursor not in seen:
        row = versions[cursor]
        if row["status"] != "approved":
            break
        history.append(row)
        seen.add(cursor)
        if row["branch_id"] != branch["id"] or row["base_id"] is None:
            break
        cursor = row["base_id"]
    if not history or (history[-1]["branch_id"] == branch["id"] and history[-1]["base_id"] is not None):
        raise ValueError("이 브랜치의 분기점을 확인할 수 없습니다.")
    snapshot_id = history[-1]["id"]
    for item in own - seen:
        row = versions[item]
        if row["status"] != "rejected" or row["base_id"] not in seen:
            raise ValueError("현재 이력에 연결되지 않은 버전이 있어 분리할 수 없습니다.")
        history.append(row)
    for row in history:
        if row["id"] == snapshot_id:
            continue
        for field in ("base_id", "merge_parent_id", "restored_from"):
            parent = row[field]
            if parent is not None and (parent not in seen or versions[parent]["number"] >= row["number"]):
                raise ValueError("다른 브랜치의 병합 또는 복원 기록을 포함하여 분리할 수 없습니다.")
    return sorted(history, key=lambda row: row["number"]), snapshot_id
