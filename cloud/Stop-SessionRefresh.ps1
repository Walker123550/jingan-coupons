param([switch]$Guard, [string]$SessionId = '')
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'WindowsProxy.ps1')
if ($Guard) { Start-Sleep -Seconds 180 }
$private = Join-Path $PSScriptRoot 'private'
$statePath = Join-Path $private 'refresh-process.json'
if (-not (Test-Path -LiteralPath $statePath)) { return }
$state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json
if ($Guard -and $state.sessionId -ne $SessionId) { return }
$registry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
$current = Get-ItemProperty -LiteralPath $registry
# Do not overwrite a new proxy setting the user or another app selected meanwhile.
if ($current.ProxyServer -eq '127.0.0.1:18080') {
    foreach ($item in $state.original) {
        if ($item.exists) {
            Set-ItemProperty -LiteralPath $registry -Name $item.name -Value $item.value
        } else {
            Remove-ItemProperty -LiteralPath $registry -Name $item.name -ErrorAction SilentlyContinue
        }
    }
    if ($state.connections) {
        $connectionKey = $registry + '\Connections'
        foreach ($property in $state.connections.PSObject.Properties) {
            if ($property.Name -in @('DefaultConnectionSettings','SavedLegacySettings')) {
                Set-ItemProperty -LiteralPath $connectionKey -Name $property.Name -Value ([Convert]::FromBase64String([string]$property.Value))
            }
        }
    }
    [JinganProxySettings]::Notify()
}
$process = Get-Process -Id $state.pid -ErrorAction SilentlyContinue
if ($process -and $process.StartTime.ToUniversalTime().Ticks.ToString() -eq $state.startTicks) {
    Stop-Process -Id $state.pid -ErrorAction SilentlyContinue
}
if ($state.certificateAdded) {
    $certificatePath = 'Cert:\CurrentUser\Root\' + $state.thumbprint
    if (Test-Path -LiteralPath $certificatePath) { Remove-Item -LiteralPath $certificatePath }
}
Remove-Item -LiteralPath $statePath
Write-Output 'Original proxy restored; temporary capture stopped and temporary trust removed.'
