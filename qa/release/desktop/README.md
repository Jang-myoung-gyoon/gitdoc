# Installed GitDoc desktop QA

`desktop.docx.create-format-save-reopen` runs once per candidate OS. It locates controls through macOS Accessibility or Windows UI Automation, then clicks them and types through the OS. It creates a blank DOCX, types `left old right`, selects and replaces `old` with `new`, selects the replacement, and clicks **B**. After saving the revision, it closes the fixture app. A second launch opens the saved version by its library row and uses the editor's Find control to load the matching text.

The runner captures app windows and checks both the displayed app version and installed metadata against the candidate version. The saved DOCX's OOXML must contain exactly `left new right`, with bold applied to `new` alone. The original DOCX bytes must still match the blank version captured before editing.

## Candidate CI invocation

The release controller invokes this driver with `--context PATH --result PATH` on its disposable Actions runner. It uses the already installed candidate and the controller's isolated profile and synthetic database. The driver records `desktop.docx.selection-save-reopen` in the result array and writes `desktop-handoff.json` after the saved DOCX, reopen, and required screenshots pass verification. See [the installed QA contract](../CONTRACT.ko.md).

## Standalone invocation

Run after downloading the exact candidate artifact onto a dedicated, disposable desktop runner. Use a clean runner account, an unlocked interactive session, and the US keyboard layout. Allow one QA input driver per desktop. On macOS, the runner process already needs Accessibility and Screen Recording access. The runner checks access without requesting it. Use a Windows runner started from the active desktop rather than a service in session 0. The Inno installer registers GitDoc in the runner account, so the Windows fixture VM or account must start fresh and be discarded after the job.

Use Python 3.11 or newer on the runner and install `qa/release/desktop/requirements.txt`. Pass the commit, version, and expected SHA-256 from the candidate's build evidence. The same command works in PowerShell with the platform-specific arguments.

```sh
python3 -m pip install -r qa/release/desktop/requirements.txt
python3 -B qa/release/desktop/run.py --target macos \
  --commit "$CANDIDATE_COMMIT" --version "$CANDIDATE_VERSION" \
  --package "$CANDIDATE_PACKAGE" --package-sha256 "$CANDIDATE_SHA256" \
  --output "$RUNNER_TEMP/desktop-qa-macos" --isolated-session
```

For Windows, use `--target windows`, the x64 setup EXE, and a separate output directory. The macOS path verifies the Developer ID DMG, mounts it read-only, copies `GitDoc.app` into the fixture directory, and verifies its signature. The Windows path requires valid Authenticode on the installer before starting it and on `gitdoc-desktop.exe` before launching the app. An unsigned Windows candidate yields `blocked` with `failure_kind: package_signature`. Use `--isolated-session` only when the CI job has reserved that desktop. Omit it when there is no reserved session, which still produces a blocked result. An unavailable candidate may be recorded by omitting `--package`.

Always collect `result.json` and the files named in its `evidence` array, including after a nonzero exit. Each run uses a fresh evidence directory. Exit codes are `0` for pass, `1` for fail, and `2` for blocked. `package_sha256` is the observed digest, or `null` if the installer is missing. Logs include the identity checks, GUI actions, fixture process details, and PID exit checks. CI should upload the referenced files and leave the staged installer, installed files, and throwaway profile on the disposable runner.

## Local web handoff

On pass, give the local web step `web-handoff.json` and the `gitdoc-ui-qa.sqlite3` file beside it. Include any SQLite sidecars named in the evidence. Use the same relative database filename as `DOCVERS_DB` and the document ID, base version ID, and target version ID from the handoff. The expected text and two content hashes support independent checks. Direct SQLite and OOXML reads are storage assertions. Window screenshots and the action log document GUI input and reopen.

Run the targeted synthetic storage and evidence tests with `python3 -B -m unittest discover -s qa/release/desktop -v`. Installed-app results require the candidate package and the session described above.
