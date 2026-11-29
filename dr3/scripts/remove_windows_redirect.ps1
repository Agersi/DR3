param()

$ErrorActionPreference = "Stop"

function Test-IsAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Restart-Elevated {
    $argList = @(
        "-ExecutionPolicy", "Bypass",
        "-File", ('"{0}"' -f $PSCommandPath)
    )

    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList $argList | Out-Null
    exit 0
}

if (-not (Test-IsAdministrator)) {
    Write-Host "Requesting administrator access to remove hosts entries..."
    Restart-Elevated
}

$hostsPath = Join-Path $env:WINDIR "System32\drivers\etc\hosts"

if (-not (Test-Path $hostsPath)) {
    Write-Host "Hosts file not found."
    exit 0
}

$existing = Get-Content -LiteralPath $hostsPath -Raw
if ($null -eq $existing) {
    $existing = ""
}
# Remove our current block plus the legacy pre-rename block.
$cleaned = $existing
foreach ($pair in @(@("# BEGIN DR3", "# END DR3"), @("# BEGIN DR2 COMMUNITY SERVER", "# END DR2 COMMUNITY SERVER"))) {
    $pattern = "(?ms)^" + [regex]::Escape($pair[0]) + "\r?\n.*?^" + [regex]::Escape($pair[1]) + "\r?\n?"
    $cleaned = [regex]::Replace($cleaned, $pattern, "")
}
$cleaned = $cleaned.TrimEnd("`r", "`n")

if ([string]::IsNullOrWhiteSpace($cleaned)) {
    $cleaned = ""
} else {
    $cleaned += "`r`n"
}

Set-Content -LiteralPath $hostsPath -Value $cleaned -Encoding ASCII
Write-Host "Removed DR2 community server hosts entries."
