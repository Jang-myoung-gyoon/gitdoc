"""Find editable canvas text and reuse the document-wide replacement engine."""

from editing import modify_document, valid_text
from uploads import MAX_FILE


def replace_all(extension, data, value):
    return modify_document(extension, data, value, MAX_FILE)


def page_matches(objects, query):
    index = 0
    for item in objects:
        content = item.get("text", "").replace("\v", "\n")
        start = content.find(query)
        while start >= 0:
            target = {key: item[key] for key in ("id", "cell") if key in item}
            yield {"selected": target, "text_selection": [start, start + len(query)], "find_hit": index}
            index += 1
            start = content.find(query, start + len(query))


def find_next(number, count, value, objects_on_page):
    query = valid_text(value.get("find", ""), 300)
    if not query:
        raise ValueError("찾을 문구를 입력하세요.")
    after = value.get("after")
    previous = value.get("previous") is True
    direction = -1 if previous else 1
    wrapped = None
    for offset in range(count):
        page = (number - 1 + offset * direction) % count + 1
        hits = page_matches(objects_on_page(page), query)
        if previous:
            hits = reversed(list(hits))
        for hit in hits:
            if offset or type(after) is not int or (hit["find_hit"] - after) * direction > 0:
                return page, hit
            if wrapped is None:
                wrapped = hit
    if wrapped is not None:
        return number, wrapped
    raise ValueError("편집 가능한 본문에서 찾을 문구가 없습니다.")
