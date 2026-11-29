param(
    [string]$CertPath = (Join-Path $env:APPDATA "DR3\certs\dr2server-cert.pem")
)

$ErrorActionPreference = "Stop"

function Test-IsAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Restart-Elevated {
    $argList = @(
        "-ExecutionPolicy", "Bypass",
        "-File", ('"{0}"' -f $PSCommandPath),
        "-CertPath", ('"{0}"' -f $CertPath)
    )

    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList $argList | Out-Null
    exit 0
}

if (-not (Test-IsAdministrator)) {
    Write-Host "Requesting administrator access to install the certificate..."
    Restart-Elevated
}

if (-not (Test-Path -LiteralPath $CertPath)) {
    Write-Host "Certificate not found: $CertPath"
    Write-Host "Start DR3 once first - it generates the certificate in %APPDATA%\DR3\certs."
    exit 1
}

# Machine Root store (same store the DR3 app's elevated helper targets), so the
# game trusts the local server for every user on this PC.
Import-Certificate -FilePath $CertPath -CertStoreLocation "Cert:\LocalMachine\Root" | Out-Null
Write-Host "Installed certificate into LocalMachine\Root: $CertPath"
