//! Exact RGB comparison for editor regressions. Rectangles are pixel coordinates
//! in the before frame, with exclusive right and bottom edges.
use image::{Rgba, RgbaImage};
use std::path::Path;

pub(crate) type Region = [u32; 4];

#[derive(Debug, PartialEq, Eq)]
pub(crate) struct Differences {
    pub protected: usize,
    pub target: usize,
}

pub(crate) fn compare(
    before: &RgbaImage,
    after: &RgbaImage,
    protected: Region,
    target: Region,
) -> Differences {
    assert_eq!(before.dimensions(), after.dimensions(), "frame dimensions");
    let count = |[left, top, right, bottom]: Region| {
        assert!(left < right && top < bottom, "empty region");
        assert!(
            right <= before.width() && bottom <= before.height(),
            "region outside frame"
        );
        (top..bottom)
            .map(|y| {
                (left..right)
                    .filter(|&x| before.get_pixel(x, y).0[..3] != after.get_pixel(x, y).0[..3])
                    .count()
            })
            .sum()
    };
    Differences {
        protected: count(protected),
        target: count(target),
    }
}

#[derive(Clone, Copy)]
pub(crate) struct Checkpoint<'a> {
    pub directory: &'a Path,
    pub format: &'a str,
    pub operation: &'a str,
    pub stage: &'a str,
    pub protected: Region,
    pub target: Region,
}

impl Checkpoint<'_> {
    /// `target_changed` is relative to the before frame, including on Undo.
    pub fn check(&self, before: &RgbaImage, after: &RgbaImage, target_changed: bool) -> bool {
        let result = compare(before, after, self.protected, self.target);
        let passed = result.protected == 0 && (result.target > 0) == target_changed;
        let prefix = format!("{}-{}-{}", self.format, self.operation, self.stage);
        let report = format!(
            "{} protected={:?} changed={} target={:?} changed={} expected_target_change={}",
            prefix, self.protected, result.protected, self.target, result.target, target_changed
        );
        eprintln!("{report}");
        if !passed {
            let diff = RgbaImage::from_fn(before.width(), before.height(), |x, y| {
                if before.get_pixel(x, y).0[..3] == after.get_pixel(x, y).0[..3] {
                    Rgba([255, 255, 255, 255])
                } else {
                    Rgba([255, 0, 255, 255])
                }
            });
            for (stage, image) in [("before", before), ("after", after), ("diff", &diff)] {
                image
                    .save(self.directory.join(format!("{prefix}-{stage}.png")))
                    .unwrap();
            }
            std::fs::write(self.directory.join(format!("{prefix}.txt")), report).unwrap();
        }
        passed
    }
}

#[test]
fn rejects_a_single_protected_glyph_change_and_a_stale_frame() {
    let artifacts = std::env::var_os("DOCVERS_QA_ARTIFACTS");
    let directory = artifacts
        .as_ref()
        .map_or_else(std::env::temp_dir, std::path::PathBuf::from)
        .join(format!("gitdoc-pixel-control-{}", std::process::id()));
    std::fs::create_dir(&directory).unwrap();
    let check = Checkpoint {
        directory: &directory,
        format: "synthetic",
        operation: "size",
        stage: "immediate",
        protected: [1, 1, 3, 4],
        target: [4, 1, 6, 4],
    };
    let mut before = RgbaImage::from_pixel(8, 6, Rgba([255; 4]));
    for y in 1..4 {
        before.put_pixel(1, y, Rgba([0, 0, 0, 255]));
        before.put_pixel(4, y, Rgba([0, 0, 0, 255]));
    }
    let mut edited = before.clone();
    edited.put_pixel(5, 2, Rgba([0, 0, 0, 255]));
    assert!(check.check(&before, &edited, true));
    assert!(check.check(&before, &before, false));
    assert!(
        !Checkpoint {
            stage: "stale",
            ..check
        }
        .check(&before, &before, true)
    );
    let mut recolored = edited.clone();
    for y in 1..4 {
        recolored.put_pixel(1, y, Rgba([12, 40, 90, 255]));
    }
    assert!(!check.check(&before, &recolored, true));
    assert_eq!(
        compare(&before, &recolored, check.protected, check.target).protected,
        3
    );
    let diff = image::open(directory.join("synthetic-size-immediate-diff.png"))
        .unwrap()
        .into_rgba8();
    assert_eq!(diff.get_pixel(1, 2).0, [255, 0, 255, 255]);
    assert_eq!(diff.get_pixel(2, 2).0, [255; 4]);
    if artifacts.is_none() {
        std::fs::remove_dir_all(directory).unwrap();
    }
}
