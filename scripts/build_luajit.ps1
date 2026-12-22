# Build the pinned LuaJIT into .\vendor\luajit on Windows (x64), with MSVC.
# The Windows counterpart of scripts/build_luajit.sh; release wheels bundle
# vendor\luajit\bin\luajit.exe so users don't need to install LuaJIT.
#
# Requirements: git, and Visual Studio (or its Build Tools) with the
# "Desktop development with C++" workload. Run it from a "x64 Native Tools"
# developer prompt, or from any PowerShell: if cl.exe isn't on PATH the script
# finds Visual Studio with vswhere and loads vcvars64.bat itself.
#
#   powershell -ExecutionPolicy Bypass -File scripts\build_luajit.ps1
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Root = Split-Path -Parent $PSScriptRoot
$Src = Join-Path $Root 'vendor\luajit-src'
$Out = Join-Path $Root 'vendor\luajit'

# Same pin as the shell scripts: read LUAJIT_COMMIT from scripts/pins.env.
$pin = Select-String -Path (Join-Path $PSScriptRoot 'pins.env') -Pattern '^\s*LUAJIT_COMMIT=([0-9a-f]{40})\s*$'
if (-not $pin) { throw 'LUAJIT_COMMIT not found in scripts/pins.env' }
$Commit = $pin.Matches[0].Groups[1].Value

function Invoke-Git {
    & git -C $Src @args
    if ($LASTEXITCODE -ne 0) { throw "git $args failed (exit $LASTEXITCODE)" }
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "'git' not found on PATH" }
if (-not (Test-Path (Join-Path $Src '.git'))) {
    New-Item -ItemType Directory -Force -Path $Src | Out-Null
    & git init -q $Src
    if ($LASTEXITCODE -ne 0) { throw 'git init failed' }
    Invoke-Git remote add origin https://github.com/LuaJIT/LuaJIT.git
}
Write-Host "Fetching LuaJIT @ $($Commit.Substring(0, 12)) ..."
# Full commit object (not a tarball or blob-filtered fetch): LuaJIT derives its
# version number from the commit timestamp via `git show`.
Invoke-Git -c core.autocrlf=false fetch -q --depth 1 origin $Commit
Invoke-Git -c core.autocrlf=false -c advice.detachedHead=false checkout -q -f FETCH_HEAD
Invoke-Git clean -qfdx

# msvcbuild.bat needs the MSVC environment (cl, link, lib). "static" links the
# Lua core into luajit.exe (no lua51.dll); cl's default /MT links the C runtime
# statically too, so the exe has no Visual C++ runtime dependency.
$vcvars = $null
if (-not (Get-Command cl.exe -ErrorAction SilentlyContinue)) {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (-not (Test-Path $vswhere)) {
        throw 'cl.exe not on PATH and Visual Studio not found. Install the Visual Studio Build Tools (C++ workload) or run this from a developer prompt.'
    }
    $vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (-not $vs) { throw 'Visual Studio found, but without the C++ x64 build tools.' }
    $vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
}

Write-Host 'Building LuaJIT ...'
# A small batch file avoids PowerShell/cmd quoting differences across versions.
$bat = Join-Path ([System.IO.Path]::GetTempPath()) "exalt-luajit-build-$PID.cmd"
$lines = @('@echo off')
if ($vcvars) { $lines += "call `"$vcvars`" >nul || exit /b 1" }
$lines += "cd /d `"$(Join-Path $Src 'src')`" || exit /b 1"
$lines += 'call msvcbuild.bat static'
Set-Content -Path $bat -Value $lines -Encoding Ascii
try {
    & cmd.exe /d /c $bat
    if ($LASTEXITCODE -ne 0) { throw "msvcbuild.bat failed (exit $LASTEXITCODE)" }
} finally {
    Remove-Item -Force $bat -ErrorAction SilentlyContinue
}
if (-not (Test-Path (Join-Path $Src 'src\luajit.exe'))) { throw 'msvcbuild.bat finished but src\luajit.exe is missing' }

if (Test-Path $Out) { Remove-Item -Recurse -Force $Out }
New-Item -ItemType Directory -Force -Path (Join-Path $Out 'bin') | Out-Null
Copy-Item (Join-Path $Src 'src\luajit.exe') (Join-Path $Out 'bin\luajit.exe')
Copy-Item (Join-Path $Src 'COPYRIGHT') (Join-Path $Out 'COPYRIGHT')
$exe = Join-Path $Out 'bin\luajit.exe'
Write-Host "OK: $(& $exe -v)"
