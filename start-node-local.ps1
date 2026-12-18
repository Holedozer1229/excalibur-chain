$ErrorActionPreference = 'Stop'

$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$chain = Join-Path $root 'chain.jsonl'
$node = Join-Path $root 'fork_node.py'

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Project interpreter not found: $python"
}
if (-not (Test-Path -LiteralPath $chain -PathType Leaf)) {
    throw "Chain data not found: $chain"
}

$env:EXCAL_CHAIN_FILE = $chain
$env:FORK_RPC_HOST = '127.0.0.1'
$env:FORK_P2P_HOST = '127.0.0.1'
$env:FORK_P2P_SEEDS = ''
$env:EXCAL_PROMETHEUS_HOST = '127.0.0.1'

Set-Location -LiteralPath $root
& $python $node $chain
exit $LASTEXITCODE