# Build the self-contained GitDoc folder and its Inno Setup installer for Windows x64.
#   GITDOC_NATIVE_DIR      folder with prebuilt gitdoc-desktop.exe and gitdoc-pdf.exe (skips Cargo)
#   GITDOC_PYTHON_ARCHIVE  local copy of the pinned Python archive (skips the download)
#   GITDOC_RHWP_ARCHIVE     local copy of the pinned rhwp CLI archive
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
Set-Location (Split-Path $PSScriptRoot -Parent)

$pythonArchive = "cpython-3.12.16+20261124-x86_64-pc-windows-msvc-install_only.tar.gz"
$pythonUrl = "https://github.com/astral-sh/python-build-standalone/releases/download/20261124/cpython-3.12.16%2B20261124-x86_64-pc-windows-msvc-install_only.tar.gz"
$pythonSha256 = "8152ff5b6c6c044ddbbaa3531dda59cb9ce5bd6cb670d4c9ac2e3ab91afa8778"

function Check($message) { if ($LASTEXITCODE -ne 0) { throw $message } }

function Install-RhwpRuntime($destination) {
    # rhwp 0.9.0 imports MSVCP140 and VCRUNTIME140. Use the licensed Visual Studio
    # app-local redistributables, including the x64 runtime's companion DLL.
    $vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
    $vs = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Redist.14.Latest -property installationPath
    Check "Could not locate the Visual C++ Redistributable component"
    if (-not $vs) { throw "Install the stable Visual Studio C++ x64 Redistributable build component to package rhwp." }
    $versionFile = Join-Path $vs "VC\Auxiliary\Build\Microsoft.VCRedistVersion.default.txt"
    $redistVersion = (Get-Content -LiteralPath $versionFile -Raw).Trim()
    if ($redistVersion -notmatch '^14\.\d+\.\d+$') { throw "Unexpected Visual C++ Redistributable version: $redistVersion" }
    $redist = @(Get-ChildItem -LiteralPath (Join-Path $vs "VC\Redist\MSVC\$redistVersion\x64") -Directory |
        Where-Object Name -Match '^Microsoft\.VC14\d\.CRT$')
    if ($redist.Count -ne 1) { throw "Expected one Visual C++ x64 CRT folder for $redistVersion." }
    foreach ($name in @("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")) {
        $file = Join-Path $redist[0].FullName $name
        $signature = Get-AuthenticodeSignature -LiteralPath $file
        if ($signature.Status -ne "Valid" -or $signature.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation(?:,|$)') {
            throw "Invalid Microsoft signature on rhwp dependency $file"
        }
        Copy-Item -LiteralPath $file -Destination $destination
        Write-Host "rhwp: app-local $name from Visual C++ Redistributable $redistVersion"
    }
}

$project = "apps\desktop\native"
$version = (Select-String -Path "$project\Cargo.toml" -Pattern '^version = "(.*)"$' | Select-Object -First 1).Matches.Groups[1].Value
if (-not $version) { throw "version not found in $project\Cargo.toml" }
$stage = "dist\windows\GitDoc"
$signerPins = $env:GITDOC_WINDOWS_UPDATE_SIGNERS
if ($env:GITDOC_WINDOWS_RELEASE_SIGNING -ceq 'unsigned') { $signerPins = $null }
if ($env:GITDOC_DISTRIBUTION -eq 'true') {
    switch -CaseSensitive ($env:GITDOC_WINDOWS_RELEASE_SIGNING) {
        'unsigned' {}
        'signed' {
            if ([string]::IsNullOrWhiteSpace($signerPins)) {
                throw "A signed stable Windows package must embed the approved Authenticode signer pin."
            }
        }
        default { throw "Declare the signing policy for this stable Windows package." }
    }
}
if ($signerPins) {
    $pins = $signerPins.Trim() -split '\s+'
    if ($pins.Count -gt 2 -or ($pins | Where-Object { $_ -cnotmatch '^[0-9a-f]{64}$' })) {
        throw "Windows update signer pins must be one or two lowercase SHA-256 certificate digests."
    }
}

$native = $env:GITDOC_NATIVE_DIR
if (-not $native) {
    # Link the C runtime statically so the app starts without the Visual C++ redistributable.
    $env:RUSTFLAGS = "-C target-feature=+crt-static"
    cargo build --release --locked --target x86_64-pc-windows-msvc --manifest-path "$project\Cargo.toml"
    Check "cargo build failed"
    $target = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { "$project\target" }
    $native = "$target\x86_64-pc-windows-msvc\release"
}

Remove-Item -Recurse -Force "dist\windows" -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$stage\app\desktop", "dist\cache" | Out-Null
Copy-Item "$native\gitdoc-desktop.exe", "$native\gitdoc-pdf.exe" $stage
New-Item -ItemType Directory -Force "$stage\app\licenses\docx" | Out-Null
Copy-Item "$project\docx-licenses\*.txt" "$stage\app\licenses\docx"
Copy-Item "$project\vendor\winit\LICENSE" "$stage\app\licenses\LICENSE_WINIT"
Copy-Item *.py, LICENSE "$stage\app"
Copy-Item desktop\*.py, desktop\windows-update.ps1 "$stage\app\desktop"
if ($signerPins) {
    Set-Content -Path "$stage\app\WINDOWS_UPDATE_SIGNERS" -Value $pins -Encoding ascii
}
# src\ carries the entry points with the web templates and static files they serve.
Copy-Item -Recurse src "$stage\app"
New-Item -ItemType Directory -Force "$stage\app\assets" | Out-Null
Copy-Item -Recurse assets\fonts "$stage\app\assets"
New-Item -ItemType Directory -Force "$stage\app\skills" | Out-Null
Copy-Item .agents/skills/document-versions-desktop "$stage\app\skills" -Recurse
Set-Content -Path "$stage\app\PACKAGED" -Value $version -Encoding ascii

$archive = if ($env:GITDOC_PYTHON_ARCHIVE) { $env:GITDOC_PYTHON_ARCHIVE } else { "dist\cache\$pythonArchive" }
if (-not (Test-Path $archive)) { Invoke-WebRequest -Uri $pythonUrl -OutFile $archive }
if ((Get-FileHash -Algorithm SHA256 $archive).Hash -ne $pythonSha256) { throw "checksum mismatch: $archive" }
& "$env:SystemRoot\System32\tar.exe" -xzf $archive -C $stage
Check "could not unpack $archive"
$runtime = "$stage\python"
$python = "$runtime\python.exe"
& $python -m pip install --disable-pip-version-check --no-cache-dir --no-warn-script-location `
    -r requirements.txt -r requirements-desktop.txt -r requirements-mcp.txt
Check "pip install failed"
Install-RhwpRuntime $stage
& $python -B packaging/bundle-rhwp.py windows-x64 $stage "$stage\app\licenses\rhwp"
Check "rhwp bundle verification failed"
Copy-Item packaging\rhwp-windows-runtime.txt "$stage\app\licenses\rhwp"

# Drop what the engine never loads; installed entry scripts point at the build folder.
$library = "$runtime\Lib"
$unused = @("$library\test", "$library\idlelib", "$library\tkinter", "$library\turtledemo", "$library\ensurepip",
    "$library\site-packages\pip", "$runtime\tcl", "$runtime\Scripts", "$runtime\include", "$runtime\libs", "$runtime\share") +
    @(Get-ChildItem "$library\site-packages" -Directory -Filter "pip-*.dist-info" | ForEach-Object FullName) +
    @(Get-ChildItem "$runtime\DLLs" | Where-Object Name -Match '^(_tkinter|tcl|tk)' | ForEach-Object FullName)
$unused | Where-Object { Test-Path $_ } | Remove-Item -Recurse -Force
Get-ChildItem $stage -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
# Hash-based bytecode stays valid after installation, so nothing is written into the install folder.
& $python -m compileall -q --invalidation-mode unchecked-hash "$stage\app" $library | Out-Null
$global:LASTEXITCODE = 0

$iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $iscc) { $iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" }
if (-not (Test-Path $iscc)) { throw "Inno Setup 6 (iscc) is required." }
$root = (Get-Location).Path
& $iscc /Qp "/DAppVersion=$version" "/DSourceDir=$root\$stage" "/DOutputDir=$root\dist" "/DProductIcon=$root\apps\desktop\icons\gitdoc.ico" packaging\gitdoc.iss
Check "Inno Setup failed"
Write-Output "dist\GitDoc-$version-windows-x64-setup.exe"
