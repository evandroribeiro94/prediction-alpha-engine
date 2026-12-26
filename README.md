# Prediction Alpha Engine (v2.4)

Open-source, read-only & empirical paper-trading quantitative intelligence engine for **Polymarket CLOB + Kalshi V2**, with a fail-closed **HTTP 402 (`x402` Base USDC)** paywall, **GoPlus + DexScreener** live EVM token risk audits, **Polymarket 1h/24h probability movers**, live HTML dashboard, agent discovery (`/.well-known/x402`, `/llms.txt`), and a remote **JSON-RPC 2.0 MCP server (`POST /mcp`)**.

Live Gateway: `https://rexprotocol.duckdns.org/alpha/`

## Paid `x402` Endpoints (Base Mainnet USDC `eip155:8453`)
| Endpoint | Price (USDC) | Description |
| :--- | :--- | :--- |
| `GET /v1/opportunities` | `$0.005` | Active Polymarket/Kalshi opportunities with survival window metadata |
| `GET /v1/polymarket/movers` | `$0.005` | Top 1h & 24h Polymarket probability movers ranked by volatility |
| `GET /v1/token-audit` | `$0.005` | Live EVM token honeypot, tax & DEX liquidity audit (GoPlus + DexScreener) |
| `GET /v1/market-intelligence` | `$0.010` | Curated carry APR, safe maker spreads, cross-venue & risk bundle |
| `GET /v1/alerts/high-conviction` | `$0.020` | Multi-cycle confirmed alerts (`cycles_seen >= 2`) |
| `POST /v1/scan` | `$0.005` | On-demand Polymarket + Kalshi scan |

## Free Discovery & Remote MCP
- `GET /` — Live HTML telemetry dashboard (includes free top-3 24h movers demo)
- `GET /health`, `GET /v1/stats`, `GET /v1/demo/movers`, `GET /v1/public-preview`
- `GET /.well-known/x402` & `GET /llms.txt` — Machine-readable Bazaar discovery manifest
- `POST /mcp` — Remote JSON-RPC 2.0 MCP endpoint (`initialize`, `tools/list`, `tools/call`)

## Quickstart
```powershell
pip install -e .
python -m pytest -v
python client/x402_client.py discover
python -m src.cli run-all --host 127.0.0.1 --port 8402 --interval 20 --enforce-x402
```
