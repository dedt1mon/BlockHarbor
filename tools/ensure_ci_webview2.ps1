# Only the disposable Windows release runner installs this test prerequisite.
# User installations use the detected Runtime or the isolated fallback host.
$ErrorActionPreference = "Stop"
if ($env:GITHUB_ACTIONS -ne "true" -or $env:RUNNER_OS -ne "Windows" -or [string]::IsNullOrWhiteSpace($env:RUNNER_TEMP)) {
    throw "This Runtime preparation script is restricted to the Windows CI runner."
}

function Get-WebViewRuntimeVersion {
    $keys = @(
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
        "HKCU:\Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    )
    foreach ($key in $keys) {
        $item = Get-ItemProperty -LiteralPath $key -Name "pv" -ErrorAction SilentlyContinue
        $parsed = $null
        if ($item -and [version]::TryParse([string]$item.pv, [ref]$parsed) -and $parsed -gt [version]"0.0.0.0") {
            return $parsed.ToString()
        }
    }
    return $null
}

$runtimeVersion = Get-WebViewRuntimeVersion
if ($runtimeVersion) {
    Write-Host "WebView2 Runtime already available: $runtimeVersion"
    exit 0
}

# Microsoft documents this Bootstrapper URL and /silent /install deployment:
# https://learn.microsoft.com/dotnet/api/microsoft.identity.client.msalerror.webview2notinstalled
# https://learn.microsoft.com/microsoft-edge/webview2/concepts/distribution
$bootstrapper = Join-Path $env:RUNNER_TEMP "BlockHarbor-CI-WebView2Setup.exe"
try {
    Invoke-WebRequest -Uri "https://go.microsoft.com/fwlink/p/?LinkId=2124703" -OutFile $bootstrapper -TimeoutSec 90
    $signature = Get-AuthenticodeSignature -LiteralPath $bootstrapper
    if ($signature.Status -ne "Valid" -or !$signature.SignerCertificate -or
        $signature.SignerCertificate.Subject -notmatch '(^|,\s*)O=Microsoft Corporation(,|$)') {
        throw "The WebView2 Bootstrapper does not have a trusted Microsoft publisher signature."
    }
    $installer = Start-Process -FilePath $bootstrapper -ArgumentList @("/silent", "/install") -PassThru
    if (!$installer.WaitForExit(240000)) {
        throw "WebView2 Runtime installation did not finish within four minutes."
    }
    $runtimeVersion = Get-WebViewRuntimeVersion
    if (!$runtimeVersion) {
        throw "WebView2 Runtime is unavailable after installation (exit $($installer.ExitCode))."
    }
    Write-Host "WebView2 Runtime ready for native verification: $runtimeVersion"
} finally {
    Remove-Item -LiteralPath $bootstrapper -Force -ErrorAction SilentlyContinue
}
