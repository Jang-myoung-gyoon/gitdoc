$ErrorActionPreference = 'Stop'

if (-not $env:ProgramFiles -or -not (Test-Path -LiteralPath $env:ProgramFiles -PathType Container)) {
    throw "ProgramFiles does not name an existing Windows directory: $env:ProgramFiles"
}
$program = Join-Path $env:ProgramFiles 'LibreOffice\program'
$office = Join-Path $program 'soffice.com'
$officeExe = Join-Path $program 'soffice.exe'

if (-not (Test-Path -LiteralPath $office -PathType Leaf) -or
    -not (Test-Path -LiteralPath $officeExe -PathType Leaf)) {
    $version = '26.8.3'
    # The Document Foundation's SHA-256 for the Windows x64 MSI.
    $sha256 = '0e6918c273eabbdbbd800ee0dacbbf130a14c13c2e4cec861b06dd59e015bf94'
    $name = "LibreOffice_${version}_Win_x86-64.msi"
    $installer = Join-Path $env:RUNNER_TEMP $name
    $log = Join-Path $env:RUNNER_TEMP 'gitdoc-libreoffice-msi.log'
    & curl.exe --fail --show-error --silent --location --proto '=https' --proto-redir '=https' `
        --retry 2 --output $installer "https://download.documentfoundation.org/libreoffice/stable/$version/win/x86_64/$name"
    if ($LASTEXITCODE -ne 0) { throw "LibreOffice download exited with $LASTEXITCODE" }
    $actual = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash
    if ($actual -ine $sha256) { throw "LibreOffice MSI SHA-256 mismatch. Expected $sha256, got $actual" }

    $msiexec = Join-Path $env:SystemRoot 'System32\msiexec.exe'
    $run = Start-Process -FilePath $msiexec -ArgumentList '/i', "`"$installer`"", '/quiet', '/norestart', '/L*v', "`"$log`"" -Wait -PassThru
    if ($run.ExitCode -ne 0) {
        if (Test-Path -LiteralPath $log -PathType Leaf) { Get-Content -LiteralPath $log }
        throw "LibreOffice MSI installer exited with $($run.ExitCode)"
    }
}
if (-not (Test-Path -LiteralPath $office -PathType Leaf) -or
    -not (Test-Path -LiteralPath $officeExe -PathType Leaf)) {
    throw "LibreOffice console launcher or executable is missing in $program"
}
"soffice=$office" | Out-File -LiteralPath $env:GITHUB_OUTPUT -Encoding utf8 -Append
