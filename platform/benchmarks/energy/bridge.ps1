# Windows side of the E2 CPU energy meter, for WSL2 sessions where the guest
# cannot start Windows programs. Connects to the measuring script through WSL's
# localhost forwarding and answers each "r" with the RAPL package energy
# counter (picowatt-hours). Exits on "q" or when the script goes away.
#
#   powershell -NoProfile -File bridge.ps1 [-Port 8790]
param([int]$Port = 8790, [int]$WaitSeconds = 120)

$pc = New-Object System.Diagnostics.PerformanceCounter('Energy Meter', 'Energy', 'rapl_package0_pkg', $true)
$deadline = (Get-Date).AddSeconds($WaitSeconds)
$client = $null
while (-not $client) {
    try { $client = New-Object System.Net.Sockets.TcpClient('127.0.0.1', $Port) }
    catch {
        if ((Get-Date) -gt $deadline) { throw "no listener on 127.0.0.1:$Port" }
        Start-Sleep -Milliseconds 500
    }
}
$client.NoDelay = $true
$stream = $client.GetStream()
$reader = New-Object System.IO.StreamReader($stream)
$writer = New-Object System.IO.StreamWriter($stream)
$writer.AutoFlush = $true
while ($null -ne ($line = $reader.ReadLine())) {
    if ($line -eq 'q') { break }
    $writer.WriteLine($pc.RawValue)
}
$client.Close()
