param(
    [ValidateSet("monitor", "serve", "mcp", "scan", "all")]
    [string]$Mode = "all",
    [int]$Cycles = 0,
    [double]$Interval = 20.0,
    [int]$Port = 8402,
    [switch]$EnforceX402
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

switch ($Mode) {
    "scan" {
        python -m src.cli scan
    }
    "monitor" {
        python -m src.cli monitor --cycles $Cycles --interval $Interval
    }
    "serve" {
        if ($EnforceX402) {
            python -m src.cli serve --host 127.0.0.1 --port $Port --enforce-x402
        } else {
            python -m src.cli serve --host 127.0.0.1 --port $Port
        }
    }
    "all" {
        if ($EnforceX402) {
            python -m src.cli run-all --host 127.0.0.1 --port $Port --interval $Interval --enforce-x402
        } else {
            python -m src.cli run-all --host 127.0.0.1 --port $Port --interval $Interval
        }
    }
    "mcp" {
        python -m src.cli mcp
    }
}
