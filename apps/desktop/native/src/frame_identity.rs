pub(crate) fn same_revision(
    expected: Option<&str>,
    received: Option<&str>,
    page: Option<u64>,
    frame_page: Option<u64>,
) -> bool {
    // Saved digests are SHA-256 (64 hex); resident worker revisions are 32 hex.
    received.is_some_and(|revision| {
        matches!(revision.len(), 32 | 64)
            && revision.bytes().all(|byte| byte.is_ascii_hexdigit())
    })
        && expected == received
        && frame_page.is_some()
        && page == frame_page
}

pub(crate) fn same_generation(
    expected: Result<Option<u64>, ()>,
    received: Result<Option<u64>, ()>,
) -> bool {
    matches!(expected, Ok(value) if value != Some(0) && received == Ok(value))
}

#[cfg(test)]
mod tests {
    use super::{same_generation, same_revision};

    #[test]
    fn committed_and_draft_frames_require_their_own_identity() {
        let revision = "a".repeat(64);
        assert!(same_revision(
            Some(&revision),
            Some(&revision),
            Some(1),
            Some(1)
        ));
        assert!(!same_revision(
            Some(&revision),
            Some(&revision),
            Some(1),
            Some(2)
        ));
        assert!(!same_revision(Some(&revision), None, Some(1), Some(1)));
        let resident = "a".repeat(32);
        assert!(same_revision(Some(&resident), Some(&resident), Some(1), Some(1)));
        let short = "a".repeat(31);
        assert!(!same_revision(Some(&short), Some(&short), Some(1), Some(1)));
        let not_hex = "z".repeat(32);
        assert!(!same_revision(Some(&not_hex), Some(&not_hex), Some(1), Some(1)));
        assert!(same_generation(Ok(None), Ok(None)));
        assert!(same_generation(Ok(Some(1)), Ok(Some(1))));
        assert!(!same_generation(Ok(Some(0)), Ok(Some(0))));
        assert!(!same_generation(Ok(Some(1)), Ok(None)));
        assert!(!same_generation(Err(()), Err(())));
    }
}
