# Run this yourself: temporarily trust the existing project CA and proxy for 3 minutes.
param([string]$SourceProject = (Split-Path -Parent $PSScriptRoot))
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'WindowsProxy.ps1')
$private = Join-Path $PSScriptRoot 'private'
$source = (Resolve-Path -LiteralPath $SourceProject).Path
$mitmdump = Join-Path $source '.venv-win\Scripts\mitmdump.exe'
$statePath = Join-Path $private 'refresh-process.json'
if (Test-Path -LiteralPath $statePath) { throw 'Refresh already active. Run Stop-SessionRefresh.ps1 first.' }
if (-not (Test-Path -LiteralPath (Join-Path $private 'cloud-env.json'))) { throw 'Missing existing private/cloud-env.json.' }
if (Get-NetTCPConnection -LocalPort 18080 -State Listen -ErrorAction SilentlyContinue) { throw 'Port 18080 is already occupied.' }
$registry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
$settings = Get-ItemProperty -LiteralPath $registry
if ($settings.AutoConfigURL) { throw 'PAC is active; stop and review the network configuration manually.' }
$upstream = ''
if ($settings.ProxyEnable -eq 1) {
    if ($settings.ProxyServer -notmatch '^[a-zA-Z0-9.\-]+:\d+$') { throw 'Unsupported upstream proxy format.' }
    if ($settings.ProxyServer -eq '127.0.0.1:18080') { throw 'Existing proxy already points to capture port.' }
    $upstream = [string]$settings.ProxyServer
}
$original = @()
foreach ($name in @('ProxyEnable','ProxyServer','ProxyOverride','AutoConfigURL')) {
    $property = $settings.PSObject.Properties[$name]
    $original += @{name=$name;exists=($null -ne $property);value=$(if($property){$property.Value}else{$null})}
}
$conf = Join-Path $private 'refresh-mitm'
New-Item -ItemType Directory -Path $conf -Force | Out-Null
foreach ($name in @('mitmproxy-ca.pem','mitmproxy-ca-cert.pem','mitmproxy-ca-cert.cer','mitmproxy-dhparam.pem')) {
    Copy-Item -LiteralPath (Join-Path $source ('private\mitm\'+$name)) -Destination $conf -Force
}
$certificateFile = Join-Path $conf 'mitmproxy-ca-cert.cer'
$certificate = [System.Security.Cryptography.X509Certificates.X509Certificate2]::new($certificateFile)
$alreadyTrusted = [bool](Get-ChildItem -LiteralPath 'Cert:\CurrentUser\Root' | Where-Object Thumbprint -eq $certificate.Thumbprint)
$arguments = @('--quiet','--listen-host','127.0.0.1','--listen-port','18080','--set',('confdir='+$conf),'--set','block_global=true','-s',(Join-Path $PSScriptRoot 'refresh_capture.py'))
if ($upstream) { $arguments += @('--mode',('upstream:http://'+$upstream)) }
$process = Start-Process -FilePath $mitmdump -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $private 'refresh.stdout.log') -RedirectStandardError (Join-Path $private 'refresh.stderr.log')
$state = @{sessionId=[guid]::NewGuid().ToString();pid=$process.Id;startTicks=$process.StartTime.ToUniversalTime().Ticks.ToString();original=$original;connections=(Get-JinganConnectionSnapshot);thumbprint=$certificate.Thumbprint;certificateAdded=(-not $alreadyTrusted)}
$state | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $statePath -Encoding UTF8
try {
    # Launch cleanup before changing certificate trust or proxy. No persistent scheduled task.
    Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File',(Join-Path $PSScriptRoot 'Stop-SessionRefresh.ps1'),'-Guard','-SessionId',$state.sessionId) -WindowStyle Hidden
    if (-not $alreadyTrusted) {
        Write-Output 'Windows may ask you to trust the existing project capture certificate.'
        Import-Certificate -FilePath $certificateFile -CertStoreLocation 'Cert:\CurrentUser\Root' | Out-Null
    }
    if (-not (Get-ChildItem -LiteralPath 'Cert:\CurrentUser\Root' | Where-Object Thumbprint -eq $certificate.Thumbprint)) { throw 'Certificate trust was not completed.' }
    $ready = $false
    for ($attempt=0; $attempt -lt 30; $attempt++) {
        $process.Refresh()
        if ($process.HasExited) { throw 'Capture exited. See private/refresh.stderr.log.' }
        if (Get-NetTCPConnection -LocalPort 18080 -State Listen -ErrorAction SilentlyContinue) { $ready=$true; break }
        Start-Sleep -Milliseconds 200
    }
    if (-not $ready) { throw 'Capture listener did not start.' }
    Set-ItemProperty -LiteralPath $registry -Name ProxyServer -Value '127.0.0.1:18080'
    Set-ItemProperty -LiteralPath $registry -Name ProxyEnable -Value 1
    [JinganProxySettings]::Apply('127.0.0.1:18080', [string]$settings.ProxyOverride)
    if ([JinganProxySettings]::Read() -ne '127.0.0.1:18080') { throw 'Effective Windows proxy did not switch to capture.' }
    Write-Output 'READY: Reopen the official mini-program, log in, then open My/Profile.'
    Write-Output 'Keep this window open. Waiting for a SUCCESS marker; cleanup is automatic.'
    $deadline = [DateTime]::UtcNow.AddSeconds(150)
    $captured = $false
    $beganUnix = ([DateTimeOffset]$process.StartTime.ToUniversalTime()).ToUnixTimeSeconds()
    while ([DateTime]::UtcNow -lt $deadline) {
        $statusPath = Join-Path $private 'refresh-status.json'
        if (Test-Path -LiteralPath $statusPath) {
            $status = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
            if ($status.state -eq 'session_refreshed' -and [double]$status.time_unix -ge $beganUnix) {
                $captured = $true
                Write-Output 'SUCCESS: New authenticated session captured. Local cloud-env.json updated.'
                break
            }
        }
        $process.Refresh()
        if ($process.HasExited) { throw 'Capture exited before refreshing. See private/refresh.stderr.log.' }
        $liveProxy = Get-ItemProperty -LiteralPath $registry
        if ($liveProxy.ProxyEnable -ne 1 -or $liveProxy.ProxyServer -ne '127.0.0.1:18080') {
            throw 'PROXY_CHANGED: Another app changed the system proxy. Pause its proxy guard and retry, keeping its proxy service running.'
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $captured) { Write-Output 'NOT_CAPTURED: No successful profile request received. Do not deploy the old configuration.' }
} catch {
    throw
} finally {
    & (Join-Path $PSScriptRoot 'Stop-SessionRefresh.ps1')
}
