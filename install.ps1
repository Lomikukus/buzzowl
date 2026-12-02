# Buzzowl installer for Windows - one command from a fresh machine to a running app.
# (macOS and Linux: use ./install.sh, which does the same steps.)
#
#   Double-click install.cmd, or in PowerShell:
#
#   powershell -ExecutionPolicy Bypass -File install.ps1            install, or start again
#   powershell -ExecutionPolicy Bypass -File install.ps1 stop       stop; your data stays
#   powershell -ExecutionPolicy Bypass -File install.ps1 status     what is running, and the link
#   powershell -ExecutionPolicy Bypass -File install.ps1 link       print the link to open
#
# Options:
#   -NoBrowser   skip the page-rendering browser containers (saves ~2.5 GB of
#                disk and ~1.2 GB of memory; agents read pages over plain HTTP)
#   -NoOpen      do not open a web browser when done
#   -EnvOnly     only write .env, start nothing
#
# You never edit a file: the secrets the containers share are generated here,
# and everything a person has to provide (their account, the AI model key, the
# Telegram bot) is entered in the app. Running it again is safe - existing
# secrets and data are kept.
#
# Needs Docker Desktop (or Podman with compose) and Git.
#
# Keep this file plain ASCII and free of PowerShell 7-only syntax: Windows ships
# PowerShell 5.1, which reads a file without a byte-order mark as ANSI.

param(
    [Parameter(Position = 0)]
    [ValidateSet('start', 'stop', 'status', 'link')]
    [string]$Command = 'start',
    [switch]$NoBrowser,
    [switch]$NoOpen,
    [switch]$EnvOnly
)

$ErrorActionPreference = 'Stop'

$RepoUrl = if ($env:BUZZOWL_REPO_URL) { $env:BUZZOWL_REPO_URL } else { 'https://github.com/Lomikukus/buzzowl.git' }
$AppUrl = 'http://localhost:8000'
$HealthUrl = 'http://127.0.0.1:8000/api/health'
$WaitSeconds = if ($env:BUZZOWL_WAIT_SECONDS) { [int]$env:BUZZOWL_WAIT_SECONDS } else { 900 }
$OnWindows = ($env:OS -eq 'Windows_NT')

function Say([string]$Text) { Write-Host $Text }
function Step([string]$Text) { Write-Host ''; Write-Host "==> $Text" }
function Note([string]$Text) { Write-Host "Note: $Text" -ForegroundColor Yellow }
function Fail([string]$Text) {
    Write-Host ''
    Write-Host "Install stopped: $Text" -ForegroundColor Red
    exit 1
}

# Runs a program without letting what it prints to its error stream stop the
# script (Docker writes its progress there). Returns the exit code.
function Invoke-Quiet([string]$Exe, [string[]]$Arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Exe @Arguments *> $null
        return $LASTEXITCODE
    } catch {
        return 127
    } finally {
        $ErrorActionPreference = $previous
    }
}

function Test-Program([string]$Name) {
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

# --------------------------------------------------------------------------
# Where the app lives. Piped from the web (irm ... | iex) there is no checkout
# yet: fetch one, then hand over to the copy inside it.
# --------------------------------------------------------------------------
$Here = $PSScriptRoot
if (-not $Here -or -not (Test-Path (Join-Path $Here 'docker-compose.yml'))) {
    $target = if ($env:BUZZOWL_DIR) { $env:BUZZOWL_DIR } else { Join-Path (Get-Location).Path 'buzzowl' }
    if (-not (Test-Path (Join-Path $target 'docker-compose.yml'))) {
        if (-not (Test-Program 'git')) { Fail 'Git is needed to download Buzzowl. Install Git for Windows (https://git-scm.com) and run this again.' }
        Step "Downloading Buzzowl into $target"
        & git clone --depth 1 $RepoUrl $target
        if ($LASTEXITCODE -ne 0) { Fail 'the download failed.' }
    }
    $forward = @($Command)
    if ($NoBrowser) { $forward += '-NoBrowser' }
    if ($NoOpen) { $forward += '-NoOpen' }
    if ($EnvOnly) { $forward += '-EnvOnly' }
    $shell = (Get-Process -Id $PID).Path
    & $shell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $target 'install.ps1') @forward
    exit $LASTEXITCODE
}
Set-Location $Here

# --------------------------------------------------------------------------
# .env - generated, never edited by hand
# --------------------------------------------------------------------------
$EnvPath = Join-Path $Here '.env'
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function New-Secret {
    $bytes = New-Object byte[] 32
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $generator.GetBytes($bytes) } finally { $generator.Dispose() }
    return (($bytes | ForEach-Object { $_.ToString('x2') }) -join '')
}

function Read-EnvLines {
    if (-not (Test-Path $EnvPath)) { return @() }
    $text = [System.IO.File]::ReadAllText($EnvPath)
    if (-not $text) { return @() }
    return @(($text -replace "`r", '').TrimEnd("`n") -split "`n")
}

# Written as UTF-8 without a byte-order mark and with Unix line endings: a BOM
# would become part of the first setting's name.
function Write-EnvLines([string[]]$Lines) {
    [System.IO.File]::WriteAllText($EnvPath, (($Lines -join "`n") + "`n"), $Utf8NoBom)
}

# Value of a setting in .env ('' when absent or blank). Never printed.
function Get-EnvValue([string]$Key) {
    $value = ''
    foreach ($line in (Read-EnvLines)) {
        if ($line.StartsWith("$Key=")) { $value = $line.Substring($Key.Length + 1) }
    }
    return $value
}

# Set a setting only when it is absent or blank - an existing value is never replaced.
function Set-EnvIfMissing([string]$Key, [string]$Value) {
    if (Get-EnvValue $Key) { return }
    $lines = @(Read-EnvLines)
    $found = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i].StartsWith("$Key=")) { $lines[$i] = "$Key=$Value"; $found = $true }
    }
    if (-not $found) { $lines += "$Key=$Value" }
    Write-EnvLines $lines
}

# Only the person who installed it may read the file with the secrets.
function Protect-EnvFile {
    if ($OnWindows) {
        $account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
        $null = Invoke-Quiet 'icacls' @($EnvPath, '/inheritance:r', '/grant:r', "${account}:F")
    } elseif (Test-Program 'chmod') {
        $null = Invoke-Quiet 'chmod' @('600', $EnvPath)
    }
}

# Scripts that run inside the Linux containers must have Unix line endings. Git
# on Windows may have converted them; .gitattributes prevents that for new
# checkouts, this repairs an older one.
function Repair-LineEndings {
    foreach ($relative in @('docker-entrypoint.sh', 'docker/synapse/entrypoint.sh')) {
        $path = Join-Path $Here $relative
        if (-not (Test-Path $path)) { continue }
        $text = [System.IO.File]::ReadAllText($path)
        if ($text.Contains("`r")) {
            [System.IO.File]::WriteAllText($path, ($text -replace "`r", ''), $Utf8NoBom)
            Note "fixed Windows line endings in $relative (the container cannot start with them)."
        }
    }
}

function Get-Processor {
    if ($OnWindows) {
        $arch = $env:PROCESSOR_ARCHITEW6432
        if (-not $arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
        return $arch
    }
    return ((& uname -m) | Out-String).Trim()
}

function Write-Settings {
    $fresh = -not (Test-Path $EnvPath)
    if ($fresh) {
        Write-EnvLines @(
            '# Written by the Buzzowl installer. You do not need to edit this file.',
            '# Your account, the AI model key and the Telegram bot are set up in the app.',
            '# Keep this file: BUZZOWL_SECRET_KEY encrypts the keys saved in the app, and',
            '# they cannot be read again without it. (.env.example lists every option an',
            '# operator can add here.)'
        )
    }
    Protect-EnvFile
    $hadToken = Get-EnvValue 'AGENT_SERVICE_TOKEN'

    Set-EnvIfMissing 'AGENT_SERVICE_TOKEN' (New-Secret)
    # The key that encrypts saved API keys. On an install that already ran
    # without one, saved keys are encrypted with a key derived from the service
    # token - adding a new secret now would make them unreadable. So it is only
    # generated when nothing can have been encrypted yet.
    if (-not (Get-EnvValue 'BUZZOWL_SECRET_KEY')) {
        if ($fresh -or -not $hadToken) {
            Set-EnvIfMissing 'BUZZOWL_SECRET_KEY' (New-Secret)
        } else {
            Note 'this install runs without BUZZOWL_SECRET_KEY; leaving it that way so saved keys stay readable.'
        }
    }
    Set-EnvIfMissing 'SEARXNG_SECRET' (New-Secret)

    # The browser image is built for this machine's processor.
    $arch = Get-Processor
    if ($arch -match '^(ARM64|arm64|aarch64)$') {
        Set-EnvIfMissing 'CAMOFOX_ARCH' 'aarch64'
        Set-EnvIfMissing 'CAMOFOX_BUILD_ARCH' 'arm64'
    } elseif ($arch -match '^(AMD64|x86_64|amd64)$') {
        Set-EnvIfMissing 'CAMOFOX_ARCH' 'x86_64'
        Set-EnvIfMissing 'CAMOFOX_BUILD_ARCH' 'x86_64'
    } else {
        Note "unknown processor type '$arch' - the page browser may not build; use -NoBrowser if it fails."
    }

    $null = New-Item -ItemType Directory -Force -Path (Join-Path $Here 'data')
    Repair-LineEndings
    if ($fresh) { Say 'Created .env with fresh secrets.' } else { Say 'Kept your existing .env (filled in anything missing).' }
}

# --------------------------------------------------------------------------
# Container engine
# --------------------------------------------------------------------------
$script:Engine = ''

function Find-Engine {
    $want = $env:BUZZOWL_ENGINE
    if ($want -ne 'podman' -and (Test-Program 'docker') `
            -and (Invoke-Quiet 'docker' @('compose', 'version')) -eq 0 `
            -and (Invoke-Quiet 'docker' @('info')) -eq 0) {
        $script:Engine = 'docker'; return
    }
    if ($want -ne 'docker' -and (Test-Program 'podman') `
            -and (Invoke-Quiet 'podman' @('compose', 'version')) -eq 0 `
            -and (Invoke-Quiet 'podman' @('info')) -eq 0) {
        $script:Engine = 'podman'; return
    }
    if ((Test-Program 'docker') -and (Invoke-Quiet 'docker' @('info')) -ne 0) {
        Fail 'Docker is installed but not running. Start Docker Desktop, wait until it says "Engine running", and run this again.'
    }
    if ((Test-Program 'podman') -and (Invoke-Quiet 'podman' @('info')) -ne 0) {
        Fail "Podman is installed but its machine is not running. Run 'podman machine start' and run this again."
    }
    if ((Test-Program 'docker') -or (Test-Program 'podman')) {
        Fail "the compose plugin is missing. Install Docker Desktop (it includes it) or 'podman compose' and run this again."
    }
    Fail 'Docker was not found. Install Docker Desktop (https://docs.docker.com/desktop/setup/install/windows-install/), start it, then run this again.'
}

# Runs "<engine> compose ..." with its output shown. Returns the exit code.
function Invoke-Compose([string[]]$Arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $script:Engine (@('compose') + $Arguments) | Out-Host
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
}

# One SQL value from the app's database, '' when the database is not reachable.
function Get-DbValue([string]$Sql) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $script:Engine compose exec -T db psql -U whisper -d whisper -Atc $Sql 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $out) { return '' }
        return ([string](@($out)[0])).Trim()
    } catch {
        return ''
    } finally {
        $ErrorActionPreference = $previous
    }
}

function Test-AppUp {
    try {
        $response = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 5
        return ($response.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Test-PortBusy {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $client.Connect('127.0.0.1', 8000)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Test-Machine {
    if ($OnWindows) {
        try {
            $memoryGb = [int]((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
            if ($memoryGb -gt 0 -and $memoryGb -lt 8) {
                Note "this machine has about $memoryGb GB of memory; Buzzowl wants about 4 GB for itself. Consider -NoBrowser."
            }
        } catch { }
    }
    # Something else on port 8000 would make the app unreachable with no clear error.
    if ((Test-PortBusy) -and -not (Test-AppUp)) {
        Fail 'port 8000 is already used by another program. Stop it and run this again.'
    }
}

function Wait-UntilUp {
    $waited = 0
    Write-Host 'Waiting for Buzzowl to answer' -NoNewline
    while (-not (Test-AppUp)) {
        if ($waited -ge $WaitSeconds) {
            Write-Host ''
            Fail "Buzzowl did not answer after $([int]($WaitSeconds / 60)) minutes. See what it says with: $($script:Engine) compose logs --tail 50 server"
        }
        Write-Host '.' -NoNewline
        Start-Sleep -Seconds 5
        $waited += 5
    }
    Write-Host ' up.'
}

# The link a person opens. A fresh install has no account yet: the server made a
# one-time setup key on first start, and the link carries it after the '#', where
# it is never sent to a server or written to an access log.
function Get-Link {
    $orgs = Get-DbValue 'SELECT COUNT(*) FROM orgs'
    if ($orgs -ne '0') { return "$AppUrl/login" }
    $key = Get-DbValue 'SELECT reg_key FROM registration_keys WHERE used_at IS NULL AND (expires_at IS NULL OR expires_at > NOW()) ORDER BY id LIMIT 1'
    if ($key) { return "$AppUrl/login#setup=$key" }
    return "$AppUrl/login"
}

function Show-Result {
    $link = Get-Link
    Say ''
    Say 'Buzzowl is running.'
    Say ''
    if ($link.Contains('#setup=')) {
        Say '  Create your account here (one-time link, do not share it):'
        Say "    $link"
        Say ''
        Say '  After that the app asks for your AI model key - that is the whole setup.'
    } else {
        Say "  Open:  $link"
    }
    Say ''
    Say '  Stop it:      install.cmd stop'
    Say '  Start again:  install.cmd'
    if (-not $NoOpen) {
        try { Start-Process $link } catch { }
    }
}

# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------
switch ($Command) {
    'stop' {
        Find-Engine
        Step 'Stopping Buzzowl (your data stays)'
        $null = Invoke-Compose @('stop')
        Say 'Stopped. Start it again with install.cmd'
    }
    'status' {
        Find-Engine
        $null = Invoke-Compose @('ps')
        Say ''
        if (Test-AppUp) { Say "Buzzowl is running:  $(Get-Link)" } else { Say 'Buzzowl is not answering. Start it with install.cmd' }
    }
    'link' {
        Find-Engine
        if (-not (Test-AppUp)) { Fail 'Buzzowl is not running. Start it with install.cmd' }
        Say (Get-Link)
    }
    'start' {
        Step 'Preparing settings'
        Write-Settings
        if ($EnvOnly) { exit 0 }

        Find-Engine
        Say "Using $($script:Engine)."
        Test-Machine

        # Buzzowl's own images are rebuilt on every start, so an updated checkout
        # takes effect. The page browser comes from a third-party repository and
        # never changes between starts: compose builds it only when it is missing.
        if ($NoBrowser) {
            Step 'Building Buzzowl without the page browser'
            if ((Invoke-Compose @('build', 'server', 'agent-pi')) -ne 0) { Fail 'the build failed - the lines above say why.' }
            Step 'Starting Buzzowl'
            if ((Invoke-Compose @('up', '-d', 'db', 'searxng', 'server', 'agent-pi')) -ne 0) { Fail 'the containers did not start - the lines above say why.' }
        } else {
            Step 'Building Buzzowl (the first time takes 10-20 minutes and downloads about 4 GB)'
            if ((Invoke-Compose @('build', 'server', 'agent-pi', 'browser-service')) -ne 0) { Fail 'the build failed - the lines above say why.' }
            Step 'Starting Buzzowl'
            if ((Invoke-Compose @('up', '-d')) -ne 0) { Fail 'the containers did not start - the lines above say why.' }
        }

        Step 'Checking that it answers'
        Wait-UntilUp
        Show-Result
    }
}
