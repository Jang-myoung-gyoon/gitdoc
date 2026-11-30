"""Find editable canvas text and reuse the document-wide replacement engine."""

from editing import modify_document, valid_text
from uploads import MAX_FILE


def replace_all(extension, data, value):
    return modify_document(extension, data, value, MAX_FILE)


def find_next(number, count, value, objects_on_page):
    query = valid_text(value.get("find", ""), 300)
    if not query:
        raise ValueError("찾을 문구를 입력하세요.")
    skip = value.get("after")
    first = None
    for offset in range(count):
        page = (number - 1 + offset) % count + 1
        hit_index = 0
        for item in objects_on_page(page):
            content = item.get("text", "").replace("\v", "\n")
            start = content.find(query)
            while start >= 0:
                target = {key: item[key] for key in ("id", "cell") if key in item}
                hit = {"selected": target, "text_selection": [start, start + len(query)], "find_hit": hit_index}
                if offset or type(skip) is not int or hit_index > skip:
                    return page, hit
                if first is None:
                    first = hit
                hit_index += 1
                start = content.find(query, start + len(query))
    if first is not None:
        return number, first
    raise ValueError("편집 가능한 본문에서 찾을 문구가 없습니다.")
