# Distribution & Listing Kit — Prediction Alpha Engine (`x402` + Remote MCP)

Live Gateway: `https://rexprotocol.duckdns.org/alpha`
Receiving Address (Base Mainnet USDC): `0xc0631209FB3d3B718d8842BC987320e6CBF7F664`
Facilitator: `https://facilitator.payai.network`

---

## 1. Ready-to-Submit `awesome-x402` PR Entry
Add under **Finance / Crypto / Market Data**:

```markdown
- [Prediction Alpha Engine](https://rexprotocol.duckdns.org/alpha/) - Real-time Polymarket CLOB + Kalshi V2 quantitative intelligence (maker spreads, near-expiry carry APR, cross-venue arbitrage) and live EVM token security/liquidity audits (GoPlus + DexScreener). $0.005-$0.02 USDC per call on Base mainnet (`eip155:8453`) via PayAI facilitator or direct Base USDC `txHash`. ([Discovery](https://rexprotocol.duckdns.org/alpha/.well-known/x402) | [llms.txt](https://rexprotocol.duckdns.org/alpha/llms.txt) | [Remote MCP](https://rexprotocol.duckdns.org/alpha/mcp))
```

---

## 2. Ready-to-Use `mcp.json` for AI Agents (Claude Desktop / Cursor / OpenClaw)

```json
{
  "mcpServers": {
    "prediction-alpha-engine": {
      "url": "https://rexprotocol.duckdns.org/alpha/mcp",
      "transport": "http"
    }
  }
}
```

---

## 3. Go-Live Indexing Checklist (3 Steps)
1. **Trigger First Real Settlement (`$0.005 USDC` on Base):**
   Send `0.005 USDC` (`0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`) on Base mainnet to `0xc0631209FB3d3B718d8842BC987320e6CBF7F664` (or pay via any x402 client using `https://facilitator.payai.network`) and execute:
   ```powershell
   python client/x402_client.py call --endpoint /v1/opportunities --tx-hash 0xYOUR_BASE_TX_HASH
   ```
2. **Verify Discovery & Bazaar Metadata:**
   ```powershell
   python client/x402_client.py discover
   ```
3. **Submit PR / Registry Listing:**
   Open a PR to `xpaysh/awesome-x402` with the snippet above and submit `https://rexprotocol.duckdns.org/alpha/.well-known/x402` to `x402scan` / MCP directories.
