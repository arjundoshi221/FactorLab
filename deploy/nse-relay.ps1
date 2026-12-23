<#
.SYNOPSIS
Relay NSE filings for the India coverage list from this machine to the VPS (ADR-0021).

.DESCRIPTION
NSE redirects the VPS's datacenter address to a host that answers 403, but serves a
residential connection. The fundamentals-in daemon writes its work list, wanted.json,
to /var/lib/factorlab/app-data/nse-relay on the VPS: the India coverage symbols and the
XBRL documents it already stores. This script:

1. copies wanted.json here;
2. runs the relay (python -m factorlab.sources.nse.relay, from this repository's
   virtualenv), which fetches the NSE equity master and, per symbol, the results listings
   with every XBRL document not yet stored, the shareholding pattern, corporate actions
   and board meetings, written as JSON bundles;
3. uploads them as one archive and installs each file atomically (owner 10001, the
   containers' user) under nse-relay/, keeping the newest three bundles per symbol and
   kind.

The daemon reads only the newest bundle, so a failed or partial run changes nothing: the
relay isolates failing symbols, and a file is visible only once complete. The script
exits 1 if any step or symbol failed.

With -Register, it copies itself to %LOCALAPPDATA%\FactorLab and registers the
"FactorLab NSE relay" scheduled task (13:00 and 22:30 local time, catching up after a
missed start; the daemon runs at 02:00 IST). Without it, it relays once. The log is
%LOCALAPPDATA%\FactorLab\nse-relay.log.
#>
[CmdletBinding()]
param(
    [switch]$Register,
    [string]$VpsHost = "ubuntu@145.239.75.163",
    [string]$KeyPath = (Join-Path $HOME ".ssh\factorlab_vps_ed25519"),
    [string]$RepoRoot = "",
    [string]$Only = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

# Not a parameter default: Windows PowerShell 5.1 leaves $PSScriptRoot empty there under -File.
if (-not $RepoRoot) { $RepoRoot = Split-Path -Parent $PSScriptRoot }

$Remote = "/var/lib/factorlab/app-data/nse-relay"
$Keep = 3  # bundles kept per symbol and kind (the daemon reads the newest)
$Home_ = Join-Path $env:LOCALAPPDATA "FactorLab"
$Log = Join-Path $Home_ "nse-relay.log"
$Ssh = Join-Path $env:SystemRoot "System32\OpenSSH\ssh.exe"
$Scp = Join-Path $env:SystemRoot "System32\OpenSSH\scp.exe"
$Tar = Join-Path $env:SystemRoot "System32\tar.exe"
$SshOptions = @("-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-i", $KeyPath)
$Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"

New-Item -ItemType Directory -Force $Home_ | Out-Null

function Write-Log([string]$Message) {
    $line = "{0:u} {1}" -f (Get-Date).ToUniversalTime(), $Message
    Add-Content -Path $Log -Value $line -Encoding utf8
    Write-Host $line
}

function Invoke-Remote([string]$Command) {
    & $Ssh @SshOptions $VpsHost $Command
    if ($LASTEXITCODE) { throw "remote command exited $LASTEXITCODE" }
}

if ($Register) {
    if (-not (Test-Path $Python)) { throw "no virtualenv at $Python (run uv sync --all-packages)" }
    $installed = Join-Path $Home_ "nse-relay.ps1"
    Copy-Item -Force $PSCommandPath $installed
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument (
        "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$installed`" " +
        "-RepoRoot `"$RepoRoot`"")
    $triggers = @((New-ScheduledTaskTrigger -Daily -At "13:00"), (New-ScheduledTaskTrigger -Daily -At "22:30"))
    # The first run backfills up to 40 documents per symbol at one request a second.
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2)
    Register-ScheduledTask -TaskName "FactorLab NSE relay" -Force -Action $action `
        -Trigger $triggers -Settings $settings `
        -Description "Relay NSE filings for the India coverage list to the FactorLab VPS (deploy/nse-relay.ps1)" | Out-Null
    Write-Log "registered scheduled task running $installed with repository $RepoRoot"
    return
}

$id = [guid]::NewGuid().ToString("N")
$work = Join-Path $Home_ "nse-relay.$id"
$wanted = Join-Path $work "wanted.json"
$out = Join-Path $work "out"
$archive = Join-Path $work "relay.tgz"
$remoteWanted = "/tmp/nse-wanted.$id.json"
$remoteArchive = "/tmp/nse-relay.$id.tgz"
$failed = $false
try {
    if (-not (Test-Path $Python)) { throw "no virtualenv at $Python" }
    New-Item -ItemType Directory -Force $out | Out-Null

    Invoke-Remote "set -e; sudo -n test -f $Remote/wanted.json; sudo -n install -m 0644 $Remote/wanted.json $remoteWanted"
    try {
        & $Scp @SshOptions -q "${VpsHost}:$remoteWanted" $wanted
        if ($LASTEXITCODE) { throw "scp of wanted.json exited $LASTEXITCODE" }
    }
    finally {
        # sudo: the copy is root-owned and /tmp is sticky.
        & $Ssh @SshOptions $VpsHost "sudo -n rm -f $remoteWanted" | Out-Null
    }

    $relayArgs = @("-I", "-m", "factorlab.sources.nse.relay", "--wanted", $wanted, "--out", $out)
    if ($Only) { $relayArgs += @("--only", $Only) }
    # Native stderr through 2>&1 becomes error records; do not let them stop the script.
    Push-Location $RepoRoot
    $ErrorActionPreference = "Continue"
    try {
        & $Python @relayArgs 2>&1 | ForEach-Object { Write-Log "relay: $_" }
        $relayExit = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = "Stop"
        Pop-Location
    }
    if ($relayExit -eq 1) { $failed = $true; Write-Log "some symbols failed; relaying the rest" }
    elseif ($relayExit) { throw "relay exited $relayExit" }

    $files = @(Get-ChildItem -Recurse -File $out)
    if (-not $files) { throw "the relay wrote nothing" }
    & $Tar -czf $archive -C $out .
    if ($LASTEXITCODE) { throw "tar exited $LASTEXITCODE" }
    & $Scp @SshOptions -q $archive "${VpsHost}:$remoteArchive"
    if ($LASTEXITCODE) { throw "scp of the archive exited $LASTEXITCODE" }

    # Bundles first, the equity master last; each file appears only when complete.
    $install = @"
set -eu
s=`$(mktemp -d); trap 'rm -rf "`$s" $remoteArchive' EXIT
tar -xzf $remoteArchive -C "`$s" --no-same-owner --no-same-permissions
R=$Remote
sudo -n install -d -o 10001 -g 10001 -m 0750 "`$R" "`$R/inbox"
cd "`$s"
find inbox -type f -name '*.json' | sort | while read -r f; do
  sudo -n install -d -o 10001 -g 10001 -m 0750 "`$R/`$(dirname "`$f")"
  sudo -n install -o 10001 -g 10001 -m 0640 "`$f" "`$R/`$f.part"
  sudo -n mv -f "`$R/`$f.part" "`$R/`$f"
done
if [ -f equity_master.csv ]; then
  sudo -n install -o 10001 -g 10001 -m 0640 equity_master.csv "`$R/equity_master.csv.part"
  sudo -n mv -f "`$R/equity_master.csv.part" "`$R/equity_master.csv"
fi
sudo -n find "`$R/inbox" -mindepth 2 -maxdepth 2 -type d | while read -r d; do
  sudo -n find "`$d" -maxdepth 1 -type f -name '*.json' | sort -r | tail -n +$($Keep + 1) | sudo -n xargs -r rm -f
done
"@
    Invoke-Remote ($install -replace "`r", "")
    Write-Log "relayed $($files.Count) files from $wanted"
}
catch {
    Write-Log "FAILED: $($_.Exception.Message)"
    $failed = $true
}
finally {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $work
}
if ($failed) { exit 1 }
