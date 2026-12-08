#[derive(Clone, Copy, Debug)]
pub(crate) enum ReadRoute {
    Health,
    Index,
    Document,
    Comparison,
    Download,
    Workbook,
    Preview,
    PageImage,
    PageAlignment,
    Stylesheet,
}

impl ReadRoute {
    pub(crate) fn matching(prefix: &str, path: &str) -> Option<Self> {
        let path = path.strip_prefix(prefix)?;
        if path.is_empty() || path == "/" {
            return Some(Self::Index);
        }
        let parts: Vec<_> = path.strip_prefix('/')?.split('/').collect();
        let id = |segment: &str| {
            !segment.is_empty() && segment.bytes().all(|byte| byte.is_ascii_digit())
        };
        match parts.as_slice() {
            ["healthz"] => Some(Self::Health),
            ["static", "app.css"] => Some(Self::Stylesheet),
            ["documents", doc] if id(doc) => Some(Self::Document),
            ["documents", doc, "compare"] if id(doc) => Some(Self::Comparison),
            ["documents", doc, "page-alignment"] if id(doc) => Some(Self::PageAlignment),
            ["documents", doc, "versions", version, "file"] if id(doc) && id(version) => {
                Some(Self::Download)
            }
            ["documents", doc, "versions", version, "workbook"] if id(doc) && id(version) => {
                Some(Self::Workbook)
            }
            ["documents", doc, "versions", version, "preview"] if id(doc) && id(version) => {
                Some(Self::Preview)
            }
            ["documents", doc, "versions", version, "preview", page]
                if id(doc) && id(version) && page.strip_suffix(".png").is_some_and(id) =>
            {
                Some(Self::PageImage)
            }
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_scoped_representative_reads_use_the_engine() {
        let prefix = "/workspace/id";
        for (path, expected) in [
            ("", true),
            ("/healthz", true),
            ("/documents/1", true),
            ("/documents/1/compare", true),
            ("/documents/1/page-alignment", true),
            ("/documents/1/versions/1/file", true),
            ("/documents/1/versions/1/workbook", true),
            ("/documents/1/versions/1/preview", true),
            ("/documents/1/versions/1/preview/1.png", true),
            ("/static/app.css", true),
            ("/documents/abc", false),
            ("/documents//1", false),
            ("/documents/1/", false),
            ("/documents/1/branches/compare", false),
            ("/documents/1/pdf-page-changes", false),
            ("/documents/1/versions/1/preview/export.pdf", false),
            ("/documents/1/versions/1/preview/1/text", false),
            ("/documents/1/versions/1/notes/1", false),
        ] {
            assert_eq!(
                ReadRoute::matching(prefix, &format!("{prefix}{path}")).is_some(),
                expected,
                "{path}"
            );
            assert!(ReadRoute::matching(prefix, path).is_none(), "{path}");
        }
        assert!(ReadRoute::matching(prefix, "/workspace/id-other/healthz").is_none());
    }
}
