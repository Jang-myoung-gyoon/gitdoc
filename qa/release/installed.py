"""Install an Actions package in runner-owned storage and invoke installed QA drivers."""

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import platform
import plistlib
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory

from verify import CATALOG, PACKAGES, expected_build, read_json, require, required_cases, sha256, write_json

ROOT = Path(__file__).resolve().parent
# Keep this aligned with .github/ci/browser-reader.sh.
PLAYWRIGHT_PACKAGE = "playwright@1.63.0"
DRIVERS = {
    "desktop": ("desktop.docx.selection-save-reopen",),
    "web": ("web.docx.compare-saved", "mcp.stdio.edit-reopen", "web.viewer.print"),
}


def package_path(folder, target, version):
    name = f"GitDoc-{version}-{PACKAGES[target][0]}"
    matches = list(folder.glob(f"GitDoc-*-{PACKAGES[target][0]}"))
    require(matches == [folder / name], f"{target}: expected exactly one named installer, {name}")
    return matches[0]


def build_for(args):
    package = package_path(args.packages, args.target, args.version)
    return package, expected_build(args.target, args.mode, args.version, package, args.artifact_id)


def record(build, case_id, status, kind, observed, evidence, output):
    return {
        "case_id": case_id, **{field: build[field] for field in ("target", "commit", "version", "package_sha256")},
        "status": status, "failure_kind": kind, "observed": observed,
        "recorded_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "evidence": [{"path": evidence.relative_to(output).as_posix(), "sha256": sha256(evidence)}],
    }


def command(log, args, *, cwd=None, env=None, timeout=300):
    with log.open("ab") as out:
        out.write(("\n> " + subprocess.list2cmdline([str(arg) for arg in args]) + "\n").encode())
        out.flush()
        subprocess.run(args, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT, check=True, timeout=timeout)


def provision_browser(work, log, env):
    stage = "Node setup"
    try:
        outcome = os.environ.get("QA_NODE_SETUP")
        require(outcome == "success", f"actions/setup-node outcome: {outcome or 'missing'}")
        executable = which("node.exe" if os.name == "nt" else "node", path=env["PATH"])
        require(executable, "Node executable is missing from the runner PATH")
        node = Path(executable).resolve(strict=True)
        # Invoke npm through Node to avoid shell parsing of Windows .cmd shims and paths with spaces.
        npm = (node.parent / "node_modules/npm/bin/npm-cli.js" if os.name == "nt" else
               node.parent.parent / "lib/node_modules/npm/bin/npm-cli.js")
        command(log, [node, "--version"], cwd=work, env=env, timeout=15)
        stage = "Playwright install"
        deps = work / "browser dependencies"
        deps.mkdir()
        paths = {"NODE_PATH": str(deps / "node_modules"), "PLAYWRIGHT_BROWSERS_PATH": str(deps / "chromium")}
        setup_env = {**env, **paths}
        command(log, [node, npm, "install", "--prefix", deps, "--no-save", "--no-package-lock",
                      "--ignore-scripts", PLAYWRIGHT_PACKAGE], cwd=deps, env=setup_env, timeout=180)
        stage = "Chromium install"
        cli = Path(paths["NODE_PATH"]) / "playwright/cli.js"
        command(log, [node, cli, "install", "chromium"], cwd=deps, env=setup_env, timeout=300)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        message = f"{stage} failed: {error}"
        with log.open("a", encoding="utf-8") as evidence:
            print(message, file=evidence)
        return {"browser_setup_error": message}, {}
    return {"node": str(node)}, paths


class EnvironmentBlocked(ValueError):
    """The test host does not provide a clean installation environment."""


def check_host(target):
    if target == "macos":
        if sys.platform != "darwin" or platform.machine() != "arm64":
            raise EnvironmentBlocked("macOS arm64 runner required")
        return
    if sys.platform != "win32" or platform.machine().lower() != "amd64":
        raise EnvironmentBlocked("Windows x64 runner required")
    import winreg

    registration = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{6A2E4C0B-3C0F-4F6E-9B57-7D1B6C1F5E21}_is1"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, registration):
            raise EnvironmentBlocked("GitDoc is already installed in the Windows test account")
    except FileNotFoundError:
        pass


def runtime_paths(install_root, target):
    if target == "macos":
        contents = install_root / "Contents"
        return (contents / "Resources/app", contents / "Resources/python/bin/python3",
                contents / "MacOS/GitDoc", contents / "MacOS/gitdoc-desktop")
    desktop = install_root / "gitdoc-desktop.exe"
    return install_root / "app", install_root / "python/python.exe", desktop, desktop


def install(package, build, work, log):
    check_host(build["target"])
    install_root = work / "GitDoc"
    if build["target"] == "macos":
        install_root = work / "GitDoc.app"
        if build["signing"] == "developer-id-notarized":
            command(log, ["codesign", "--verify", "--strict", package])
            command(log, ["xcrun", "stapler", "validate", package])
        mount = work / "image"
        command(log, ["hdiutil", "attach", "-quiet", "-readonly", "-nobrowse", "-mountpoint", mount, package])
        try:
            command(log, ["ditto", mount / "GitDoc.app", install_root])
        finally:
            command(log, ["hdiutil", "detach", "-quiet", mount])
        command(log, ["codesign", "--verify", "--deep", "--strict", install_root])
        if build["signing"] == "developer-id-notarized":
            command(log, ["spctl", "--assess", "--type", "execute", "--verbose=2", install_root])
        with (install_root / "Contents/Info.plist").open("rb") as source:
            require(plistlib.load(source)["CFBundleShortVersionString"] == build["version"],
                    "macOS bundle version differs")
    else:
        command(log, ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                      "if ((Get-AuthenticodeSignature -LiteralPath $env:GITDOC_QA_SETUP).Status "
                      "-ne 'NotSigned') { exit 1 }"],
                env={**os.environ, "GITDOC_QA_SETUP": str(package)})
        command(log, [package, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/DIR={install_root}"])
    app, python, executable, native = runtime_paths(install_root, build["target"])
    if build["target"] == "windows":
        require(not (app / "WINDOWS_UPDATE_SIGNERS").exists(), "unsigned build enables automatic updates")
    marker = app / "PACKAGED"
    require(marker.is_file() and marker.read_text(encoding="ascii").strip() == build["version"],
            "packaged version differs or is missing")
    require(executable.is_file() and python.is_file() and (app / "mcp_server.py").is_file(),
            "installed runtime is incomplete")
    return install_root, app, python, executable, native


def drive(name, cases, context_path, output, env, build):
    fragment = output / f"{name}.json"
    log = output / f"{name}.log"
    script = ROOT / name / "run.py"
    try:
        require(script.is_file(), f"missing installed {name} driver: {script.relative_to(ROOT)}")
        command(log, [sys.executable, "-B", script, "--context", context_path, "--result", fragment],
                env=env, timeout=900 if name == "web" else 600)
        results = read_json(fragment)
        require(isinstance(results, list) and sorted(case["case_id"] for case in results) == sorted(cases),
                f"{name}: missing, unexpected or duplicate driver cases")
        return results
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        # A driver can report either kind of failure using its fragment and exit successfully.
        with log.open("ab") as evidence:
            evidence.write(f"Driver did not supply a usable result: {error}\n".encode())
        return [record(build, case, "blocked", "environment", str(error), log, output) for case in cases]


def run(args):
    require(os.environ.get("GITHUB_ACTIONS") == "true", "use a disposable Actions runner")
    package, build = build_for(args)
    require(json.loads(os.environ["QA_BUILD"]) == build, "package did not come from this build attempt")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    log = output / "install.log"
    results = []
    names = required_cases(read_json(CATALOG), args.target)
    require(names == {"install.identity", *(case for group in DRIVERS.values() for case in group)},
            "required cases and installed driver assignments differ")
    with TemporaryDirectory(prefix="gitdoc-installed-", dir=os.environ["RUNNER_TEMP"]) as scratch:
        work = Path(scratch).resolve()
        home = work / "home"
        home.mkdir()
        for path in ("AppData/Roaming", "AppData/Local"):
            (home / path).mkdir(parents=True)
        database = work / "gitdoc-release-qa.sqlite3"
        env = {key: value for key, value in os.environ.items()
               if not key.upper().startswith(("DOCVERS_", "PYTHON", "VIRTUAL_ENV", "QA_BUILD"))}
        env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "AppData/Roaming"),
                   LOCALAPPDATA=str(home / "AppData/Local"), DOCVERS_DB=str(database))
        try:
            try:
                install_root, app, python, executable, native = install(package.resolve(), build, work, log)
                paths_log = work / "runtime.json"
                with paths_log.open("wb") as paths:
                    subprocess.run([native, "--print-paths"], cwd=home, env=env, stdout=paths,
                                   stderr=subprocess.PIPE, check=True, timeout=60)
                runtime = read_json(paths_log)
                require(Path(runtime["root"]).resolve() == app.resolve()
                        and Path(runtime["python"]).resolve() == python.resolve(),
                        "application resolved a different engine or Python")
                with log.open("ab") as evidence:
                    evidence.write(paths_log.read_bytes())
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                # Missing tooling or timeouts prevent a result. Installer and assertion errors are failures.
                environment_errors = (EnvironmentBlocked, FileNotFoundError, subprocess.TimeoutExpired)
                kind = "environment" if isinstance(error, environment_errors) else "product"
                with log.open("ab") as evidence:
                    evidence.write(f"Install verification stopped: {error}\n".encode())
                results.append(record(build, "install.identity", "blocked" if kind == "environment" else "fail",
                                      kind, str(error), log, output))
                results.extend(record(build, case, "blocked", "environment", "installation prerequisite failed",
                                      log, output) for case in sorted(names - {"install.identity"}))
            else:
                results.append(record(build, "install.identity", "pass", None,
                                      f"Installed {build['package_name']} at version {build['version']}", log, output))
                browser_context, browser_env = provision_browser(work, output / "browser-setup.log", env)
                context = work / "context.json"
                write_json(context, {
                    "build": build, "package": str(package.resolve()), "install_root": str(install_root),
                    "app": str(app), "python": str(python), "executable": str(executable),
                    "database": str(database), "workspace": str(work), "output": str(output),
                    "handoff": str(work / "desktop-handoff.json"), "catalog": str(CATALOG),
                    "office_setup": os.environ.get("QA_OFFICE_SETUP"),
                    "soffice": os.environ.get("QA_SOFFICE"),
                    **browser_context,
                })
                for name, cases in DRIVERS.items():
                    driver_env = {**env, **browser_env} if name == "web" else env
                    results.extend(drive(name, cases, context, output, driver_env, build))
        finally:
            uninstaller = work / "GitDoc/unins000.exe"
            if args.target == "windows" and uninstaller.is_file():
                try:
                    command(output / "uninstall.log",
                            [uninstaller, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"])
                    require(not (work / "GitDoc/gitdoc-desktop.exe").exists(), "uninstall left the app behind")
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    results = [case for case in results if case["case_id"] != "install.identity"]
                    results.append(record(build, "install.identity", "fail", "product",
                                          f"Uninstall failed: {error}", output / "uninstall.log", output))
            write_json(output / "report.json", {"schema_version": 1, "build": build, "cases": results})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("build", "run"))
    parser.add_argument("--target", required=True, choices=PACKAGES)
    parser.add_argument("--mode", required=True, choices=("candidate", "rehearsal"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--packages", required=True, type=Path)
    parser.add_argument("--artifact-id", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.operation == "build":
            _, build = build_for(args)
            with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
                print(f"build={json.dumps(build, separators=(',', ':'))}", file=output)
        else:
            require(args.output is not None, "--output is required for installed QA")
            run(args)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
