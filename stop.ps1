param(
    [int]$Port = 8000,
    [int]$DashboardPort = 5173
)

$ErrorActionPreference = 'Stop'

function Stop-PortListener {
    param(
        [string]$Name,
        [int]$TargetPort
    )

    $connections = Get-NetTCPConnection -LocalPort $TargetPort -State Listen -ErrorAction SilentlyContinue
    if (-not $connections) {
        Write-Host "$Name (port $TargetPort): not running."
        return
    }

    $pids = $connections | Select-Object -ExpandProperty OwningProcess -Unique | Where-Object { $_ -gt 0 }
    foreach ($procId in $pids) {
        $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if ($proc) {
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
            Write-Host "Stopped $Name ($($proc.ProcessName), PID $procId) on port $TargetPort."
        }
    }
}

Stop-PortListener -Name 'ASF backend' -TargetPort $Port
Stop-PortListener -Name 'Dashboard' -TargetPort $DashboardPort
