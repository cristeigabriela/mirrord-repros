# Calls socket.gethostname() 8 times in Python under mirrord, with `feature.hostname` on and off,
# and counts how many times the layer asked the agent to open the pod's /etc/hostname.
# Expected with a per-process cache (as on Linux/macOS): 1 remote open for 8 calls.
param(
    [Parameter(Mandatory)][string] $Mirrord,
    [Parameter(Mandatory)][string] $KubeContext,
    [Parameter(Mandatory)][string] $Namespace,
    [string] $Target = 'pod/hostname-probe',
    [string] $Python = 'python'
)

$ErrorActionPreference = 'Stop'
$Mirrord = (Resolve-Path -LiteralPath $Mirrord).Path
$Python = (Get-Command $Python -CommandType Application).Source
$run = Join-Path $PSScriptRoot ('run-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $run | Out-Null
# Prints: the hostname, how many distinct names the 8 calls returned, and the total milliseconds.
$probe = 'import socket, time; start = time.perf_counter(); names = [socket.gethostname() for _ in range(8)]; print(names[0], len(set(names)), round((time.perf_counter() - start) * 1000, 1))'
$oldProgress = $env:MIRRORD_PROGRESS_MODE
$env:MIRRORD_PROGRESS_MODE = 'off'
try {
    Write-Output "Run files: $run"
    Write-Output 'Plain Python (hostname, distinct names, milliseconds):'
    & $Python -c $probe
    if ($LASTEXITCODE -ne 0) { throw "Python exited $LASTEXITCODE" }

    foreach ($mode in @('remote', 'local')) {
        $log = Join-Path $run "$mode.log"
        $configPath = Join-Path $run "$mode.json"
        $config = @{
            telemetry = $false
            operator = $false
            agent = @{
                namespace = $Namespace
                ttl = 5
                resources = @{
                    requests = @{ cpu = '1m'; memory = '1Mi' }
                    limits = @{ cpu = '100m'; memory = '64Mi' }
                }
            }
            feature = @{
                hostname = ($mode -eq 'remote')
                # Every ordinary file stays local, so the only remote opens are hostname reads.
                fs = 'local'
                env = $false
                # The Windows hostname hooks are installed together with the DNS hooks.
                network = @{ incoming = 'off'; outgoing = $false; dns = $true }
            }
            # The internal proxy log records each message from the layer, so opens can be counted.
            internal_proxy = @{ log_level = 'mirrord=trace'; log_destination = $log }
        }
        $config | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $configPath -Encoding ASCII
        Write-Output "mirrord with $mode hostname:"
        & $Mirrord exec --disable-version-check --context $KubeContext --target-namespace $Namespace --target $Target -f $configPath -- $Python -c $probe
        if ($LASTEXITCODE -ne 0) { throw "mirrord exited $LASTEXITCODE" }
        $opens = @(Select-String -LiteralPath $log -SimpleMatch 'message: File(Open(OpenFileRequest { path: \"/etc/hostname\"' | Where-Object { $_.Line.Contains('Message(FromLayer') })
        Write-Output "Remote /etc/hostname opens: $($opens.Count)"
    }
} finally {
    $env:MIRRORD_PROGRESS_MODE = $oldProgress
}
