"""Rules shared by document registration, version saves and review decisions."""

from dataclasses import dataclass

from .versioning import classify_change, next_label

STALE_PROPOSAL = "확정본이 변경되었습니다. 새 확정본을 기준으로 다시 제출하세요."


class MissingEntity(LookupError):
    pass


def require(row, kind):
    if row is None:
        raise MissingEntity(f"{kind}을 찾을 수 없습니다.")
    return row


def reason_for(value, kind="변경"):
    reason = value.strip()
    if not 1 <= len(reason) <= 500:
        raise ValueError(f"{kind} 사유를 1~500자로 입력하세요.")
    return reason


def validate_tracked_commit(branch, version_id, tracked_sha256, upload):
    if branch is None:
        raise ValueError("브랜치를 찾을 수 없습니다.")
    if branch["name"] == "main":
        raise ValueError("작업 브랜치에서 커밋한 뒤 main으로 병합하세요.")
    if branch["head_id"] != version_id:
        raise ValueError("브랜치에 최신 버전이 있습니다. 수정 파일을 별도로 보관하고 다시 체크아웃하세요.")
    if tracked_sha256 == upload[3]:
        raise ValueError("커밋할 변경이 없습니다.")


def validate_title(title):
    if not 1 <= len(title) <= 120:
        raise ValueError("문서 제목을 1~120자로 입력하세요.")


def validate_proposal(current, upload):
    if current["extension"] != upload[1]:
        raise ValueError("확정본과 같은 확장자의 파일을 선택하세요.")
    if current["sha256"] == upload[3]:
        raise ValueError("확정본과 같은 파일입니다.")


def review_note(action, note):
    note = note.strip()
    if action not in ("approve", "reject") or len(note) > 500:
        raise ValueError("승인 또는 반려와 함께 500자 이하의 의견을 입력하세요.")
    return note


def review_status(draft, head, action, base):
    if draft["status"] != "pending":
        raise ValueError("이미 검토가 끝난 버전입니다.")
    if action == "reject":
        return "rejected"
    if draft["base_id"] != head or draft["base_id"] != base:
        raise ValueError(STALE_PROPOSAL)
    return "approved"


@dataclass(frozen=True)
class VersionNumber:
    number: int
    label: str
    scale: str
    basis: str


def version_number(last, parent, upload):
    if last is None:
        return VersionNumber(1, next_label(None, "initial"), "initial", "initial")
    scale, basis = classify_change(upload[1], parent["extracted"] if parent else None, upload[5],
                                  identical=bool(parent and parent["sha256"] == upload[3]))
    return VersionNumber(last["number"] + 1, next_label(last["version_label"], scale), scale, basis)


def validate_size(upload):
    if len(upload[6]) != upload[2]:
        raise ValueError("저장할 문서의 파일 크기가 일치하지 않습니다.")
