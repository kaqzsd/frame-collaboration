param([string]$PythonPath, [switch]$Graphical)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new()
$OutputEncoding = [Text.UTF8Encoding]::new()
Set-Location -LiteralPath $PSScriptRoot
Write-Output 'FRAME_INSTALL|正在校验安装包完整性…'

# Verify the source-only package before creating a local environment.
$manifest = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'manifest.json') -Raw | ConvertFrom-Json
foreach ($file in $manifest.files.PSObject.Properties) {
    $relative = $file.Name
    if ($relative.Contains('..') -or [IO.Path]::IsPathRooted($relative)) { throw 'Invalid package path.' }
    $actual = (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $relative) -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $file.Value) { throw "Package checksum mismatch: $relative" }
}

$python = $null
$pythonArgs = @()
function Test-PythonVersion([string]$Executable, [string[]]$LaunchArgs) {
    # Missing launcher versions write stderr on PowerShell 5.1. Treat that as
    # a failed candidate, rather than terminating the whole installation.
    $ErrorActionPreference = 'Continue'
    & $Executable @LaunchArgs -c 'import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)' >$null 2>$null
    return ($LASTEXITCODE -eq 0)
}
if ($PythonPath) {
    $python = (Resolve-Path -LiteralPath $PythonPath).Path
    if (-not (Test-PythonVersion $python @())) { throw 'The selected Python must be version 3.12 or newer.' }
}
foreach ($candidate in @('py', 'python', 'python3')) {
    if ($python) { break }
    $command = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($command) {
        # The launcher default may still be an older Python even when a suitable
        # interpreter is installed. Probe explicit versions without changing it.
        $versions = if ($candidate -eq 'py') { @('-3.15', '-3.14', '-3.13', '-3.12', '') } else { @('') }
        foreach ($version in $versions) {
            $probeArgs = if ($version) { @($version) } else { @() }
            if (Test-PythonVersion $command.Source $probeArgs) {
                $python = $command.Source; $pythonArgs = $probeArgs; break
            }
        }
    }
}
# SSH and newly opened consoles can retain an old PATH. Check installed
# interpreters without changing their registration or the system default.
if (-not $python) {
    $locations = @()
    foreach ($root in @('HKCU:\SOFTWARE\Python\PythonCore', 'HKLM:\SOFTWARE\Python\PythonCore')) {
        if (Test-Path -LiteralPath $root) {
            foreach ($version in (Get-ChildItem -LiteralPath $root)) {
                $key = Join-Path $version.PSPath 'InstallPath'
                if (Test-Path -LiteralPath $key) {
                    $directory = (Get-Item -LiteralPath $key).GetValue('')
                    if ($directory) { $locations += (Join-Path $directory 'python.exe') }
                }
            }
        }
    }
    $standard = Join-Path $env:LOCALAPPDATA 'Programs\Python'
    if (Test-Path -LiteralPath $standard) {
        $locations += @(Get-ChildItem -LiteralPath $standard -Directory | ForEach-Object { Join-Path $_.FullName 'python.exe' })
    }
    foreach ($location in $locations) {
        if ((Test-Path -LiteralPath $location) -and (Test-PythonVersion $location @())) { $python = $location; $pythonArgs = @(); break }
    }
}
if (-not $python) {
    if ($Graphical) {
        Write-Output 'FRAME_INSTALL|NEED_PYTHON'
        exit 21
    }
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Host 'Python 3.12+ is required. The official per-user Python installer will open; complete its prompts.'
        & $winget.Source install --id Python.Python.3.13 --exact --scope user
        if ($LASTEXITCODE -ne 0) { throw 'Python installation was not completed.' }
        $installed = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
        if ((Test-Path -LiteralPath $installed) -and (Test-PythonVersion $installed @())) { $python = $installed; $pythonArgs = @() }
    }
    if (-not $python) {
        Write-Host 'Install Python 3.12 or newer from https://www.python.org/downloads/windows/ and reopen 00-connect.cmd.'
        exit 1
    }
}

$data = Join-Path $env:LOCALAPPDATA 'FrameStudioWorker'
Write-Output 'FRAME_INSTALL|正在准备本机独立工作目录…'
New-Item -ItemType Directory -Path $data -Force | Out-Null
if ((Get-Item -LiteralPath $data).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Data folder cannot be a junction or link.' }
$userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
& icacls.exe $data /inheritance:r /grant:r "*${userSid}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Cannot protect local credential directory.' }

# Repair only this installer's dedicated data tree. Older elevated Python mkdir
# calls created OWNER RIGHTS ACLs that excluded the same user's limited token.
# Inspect all entries before recursion, refusing junctions/reparse points.
$scan = New-Object 'System.Collections.Generic.Stack[string]'
$scan.Push($data)
while ($scan.Count -gt 0) {
    $folder = $scan.Pop()
    foreach ($entry in (Get-ChildItem -LiteralPath $folder -Force)) {
        if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Dedicated data contains a link; permissions were not repaired.' }
        if ($entry.PSIsContainer) { $scan.Push($entry.FullName) }
    }
}
Write-Output 'FRAME_INSTALL|正在修复本账户专用目录权限…'
$permissionBackups = Join-Path $env:LOCALAPPDATA 'FrameStudioInstallerBackups'
New-Item -ItemType Directory -Path $permissionBackups -Force | Out-Null
if ((Get-Item -LiteralPath $permissionBackups).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Permission backup folder cannot be a link.' }
$permissionBackup = Join-Path $permissionBackups ('data-acl-' + [Guid]::NewGuid().ToString('N') + '.txt')
# Codex caches can exceed MAX_PATH. Use extended paths and fail at any error;
# /C can otherwise report success after partially processing the data tree.
$aclData = '\\?\' + [IO.Path]::GetFullPath($data)
& icacls.exe $aclData /save $permissionBackup /T /Q | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Cannot back up dedicated directory permissions.' }
& icacls.exe $aclData /grant:r "*${userSid}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' /T /Q | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Dedicated directory permissions could not be repaired. Run installation as administrator using this same Windows account.' }

if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    Write-Output 'FRAME_INSTALL|正在建立独立运行环境…'
    & $python @pythonArgs -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Cannot create Python environment.' }
}
# Use direct HTTPS for this installation only, matching the website worker.
# Restore the launching process environment even if dependency setup fails.
$proxyVariables = @('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY')
$savedProxy = @{}
foreach ($key in $proxyVariables) { $savedProxy[$key] = [Environment]::GetEnvironmentVariable($key, 'Process'); [Environment]::SetEnvironmentVariable($key, $null, 'Process') }
[Environment]::SetEnvironmentVariable('NO_PROXY', '*', 'Process')
try {
    Write-Output 'FRAME_INSTALL|正在下载运行依赖，请保持网络畅通…'
    # PowerShell 5.1 can turn native stderr warnings into terminating errors.
    $ErrorActionPreference = 'Continue'
    & '.\.venv\Scripts\python.exe' -m pip --isolated install --proxy= --index-url https://pypi.org/simple --disable-pip-version-check -r requirements.txt
    $pipExit = $LASTEXITCODE
} finally {
    $ErrorActionPreference = 'Stop'
    foreach ($key in $proxyVariables) { [Environment]::SetEnvironmentVariable($key, $savedProxy[$key], 'Process') }
}
if ($pipExit -ne 0) { throw 'Dependency installation failed. Direct HTTPS access to pypi.org is required; check your network and retry.' }
Write-Output 'FRAME_INSTALL|正在运行离线自检，不调用模型…'
& '.\.venv\Scripts\python.exe' -m project_worker.selftest
if ($LASTEXITCODE -ne 0) { throw 'Local self-test failed. Keep windows-selftest-report.json and stop here.' }
Write-Output 'FRAME_INSTALL|正在准备官方 ChatGPT 客户端…'
& '.\.venv\Scripts\python.exe' -m project_worker.install_cli
if ($LASTEXITCODE -ne 0) { throw 'Official Codex CLI preparation failed. Check the network and retry.' }
Write-Output 'FRAME_INSTALL|安装完成，可以在窗口中连接网站。'
Write-Host 'Installation complete. 00-connect.cmd continues with website pairing, local subscription sign-in and connection checks.'
Write-Host 'To start accepting tasks later, open 05-start.cmd. No WSL or startup service is installed.'
