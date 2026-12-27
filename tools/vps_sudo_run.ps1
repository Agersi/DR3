# One-shot sudo VPS run with guaranteed .env restore (try/finally).
# Usage (from project root):  powershell -File tools\vps_sudo_run.ps1 -ScriptPath tools\some_script.sh [-ScriptArgs 'a b c']
# (-ScriptArgs is a single space-joined string; script args must not contain spaces.)
# Switches .env SSH_IP dr3@ -> agersi@, runs `python tools\vps.py --sudo --run-script <path> [args]`,
# then ALWAYS restores dr3@ and prints the SSH_IP line (username only) for verification.
param([Parameter(Mandatory=$true)][string]$ScriptPath, [string]$ScriptArgs = '')

$envPath = Join-Path (Get-Location) '.env'
$cur = [IO.File]::ReadAllText($envPath)
if ($cur -notmatch '(?m)^SSH_IP=dr3@') {
  Write-Warning '.env is not on the dr3@ account; aborting to avoid clobbering it.'
  exit 1
}
try {
  [IO.File]::WriteAllText($envPath, ($cur -replace '(?m)^SSH_IP=dr3@', 'SSH_IP=agersi@'))
  $cmd = @('tools\vps.py', '--sudo', '--run-script', $ScriptPath)
  if ($ScriptArgs) { $cmd += @($ScriptArgs -split ' ') }
  & python @cmd
} finally {
  [IO.File]::WriteAllText($envPath, ([IO.File]::ReadAllText($envPath) -replace '(?m)^SSH_IP=agersi@', 'SSH_IP=dr3@'))
}
Select-String -Path $envPath -Pattern '^SSH_IP=' | ForEach-Object { $_.Line }
