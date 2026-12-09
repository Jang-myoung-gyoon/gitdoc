# Desktop dependencies

`winit` is the crates.io source for 0.30.13 with a local macOS backport based on
[winit PR #4759](https://github.com/rust-windowing/winit/pull/4759).
The macOS backend change lives in `src/platform_impl/macos/{mod,view,korean_first_key}.rs`.
The local opt-in in `src/platform/macos.rs` limits it to native HWP/HWPX body input.
It lets AppKit retry the original key once if Apple 2-Set Korean returns the
initial compatibility jamo through `insertText:` without starting preedit.
Remove the override when the locked 0.30 release includes this fix.
