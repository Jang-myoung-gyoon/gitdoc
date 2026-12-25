// Explicit point sizes in a local draft. Missing entries inherit the document's formatting.
pub(super) fn remap<T: Copy + PartialEq>(
    previous: &str,
    current: &str,
    sizes: &[Option<T>],
    selection: Option<[usize; 2]>,
    typing: Option<T>,
) -> Vec<Option<T>> {
    if sizes.is_empty() && typing.is_none() {
        return Vec::new();
    }
    if previous == current {
        return sizes.to_vec();
    }
    let old: Vec<_> = previous.chars().collect();
    let new: Vec<_> = current.chars().collect();
    // The widget's selection distinguishes repeated characters on either side of an edit.
    let exact = selection.and_then(|[first, last]| {
        let end = new.len().checked_sub(old.len().checked_sub(last)?)?;
        (first <= last && first <= end && old[..first] == new[..first]
            && old[last..] == new[end..]).then_some((first, last, end))
    });
    let (left, old_end, new_end) = exact.unwrap_or_else(|| crate::editor_fonts::change_bounds(previous, current));
    let mut result = vec![None; new.len()];
    for (i, size) in result.iter_mut().enumerate() {
        *size = if i < left {
            sizes.get(i).copied().flatten()
        } else if i < new_end {
            typing.or_else(|| {
                sizes.get(left.saturating_sub(1)).copied().flatten()
            })
        } else {
            sizes.get(old_end + i - new_end).copied().flatten()
        };
    }
    while result.last() == Some(&None) {
        result.pop();
    }
    result
}

pub(super) fn runs(sizes: &[Option<u16>]) -> Vec<(usize, usize, u16)> {
    let mut start = 0;
    let mut result = Vec::new();
    for group in sizes.chunk_by(|first, next| first == next) {
        let end = start + group.len();
        if let Some(value) = group[0] {
            result.push((start, end, value));
        }
        start = end;
    }
    result
}
