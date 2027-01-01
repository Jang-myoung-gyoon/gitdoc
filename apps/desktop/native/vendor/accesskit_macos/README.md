# AccessKit macOS adapter

This is the macOS adapter for [AccessKit](https://accesskit.dev/). It exposes an AccessKit accessibility tree through the Cocoa `NSAccessibility` protocol.

## GitDoc patch

This copy comes from the crates.io release of `accesskit_macos` 0.22.2
(upstream commit `5801c4a49ff9b2c9ec3f77b3c31272d0da4c5cd3`).
GitDoc preserves the mixed toggle state as the numeric macOS checkbox value
`2` and keeps the existing ordering for accessibility value notifications.
The [Chromium macOS adapter](https://chromium.googlesource.com/chromium/src.git/+/HEAD/ui/accessibility/platform/browser_accessibility_cocoa.mm) uses the same checkbox value.

## Known issues

- The selected state of ListBox items is not reported ([#520](https://github.com/AccessKit/accesskit/issues/520))
