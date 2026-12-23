"""Optional intelligence sources, by category. All free, public and keyless.

None of these is required for an entry decision, so a missing one never loosens or tightens a
gate by itself. What each category cannot see is stated next to it and repeated in the reports.
"""
from __future__ import annotations

# name: (category, url, reliability, assets it always concerns, highest severity it may assign, title prefix)
_FORUM, _GH = "community", "https://github.com"
OPTIONAL_RSS = {
    "cftc_press": ("regulatory", "https://www.cftc.gov/RSS/RSSGP/rssgp.xml", "official", [], "high", ""),
    "cftc_enforcement": ("regulatory", "https://www.cftc.gov/RSS/RSSENF/rssenf.xml", "official", [], "high", ""),
    "fca_news": ("regulatory", "https://www.fca.org.uk/news/rss.xml", "official", [], "high", ""),
    "gov_aave": ("governance", "https://governance.aave.com/latest.rss", _FORUM, ["AAVE"], "medium", "Aave forum: "),
    "gov_uniswap": ("governance", "https://gov.uniswap.org/latest.rss", _FORUM, ["UNI"], "medium", "Uniswap forum: "),
    "gov_arbitrum": ("governance", "https://forum.arbitrum.foundation/latest.rss", _FORUM, ["ARB"], "medium", "Arbitrum forum: "),
    "gov_solana": ("governance", "https://forum.solana.com/latest.rss", _FORUM, ["SOL"], "medium", "Solana forum: "),
    "rel_bitcoin": ("projects", f"{_GH}/bitcoin/bitcoin/releases.atom", "official", ["BTC"], "medium", "Bitcoin Core release: "),
    "rel_geth": ("projects", f"{_GH}/ethereum/go-ethereum/releases.atom", "official", ["ETH"], "medium", "Ethereum geth release: "),
    "rel_agave": ("projects", f"{_GH}/anza-xyz/agave/releases.atom", "official", ["SOL"], "medium", "Solana Agave release: "),
    "rel_xrpl": ("projects", f"{_GH}/XRPLF/rippled/releases.atom", "official", ["XRP"], "medium", "XRP Ledger release: "),
    "rel_bnb": ("projects", f"{_GH}/bnb-chain/bsc/releases.atom", "official", ["BNB"], "medium", "BNB Chain release: "),
    "rel_avax": ("projects", f"{_GH}/ava-labs/avalanchego/releases.atom", "official", ["AVAX"], "medium", "Avalanche release: "),
    "rel_cardano": ("projects", f"{_GH}/IntersectMBO/cardano-node/releases.atom", "official", ["ADA"], "medium", "Cardano release: "),
    "rekt_news": ("security", "https://rekt.news/rss/feed.xml", "press", [], "medium", "Rekt: "),
}
# Handled by their own JSON readers in feeds.py.
OPTIONAL_JSON = {"hacks_defillama": "security", "federal_register": "regulatory", "liquidations_okx": "liquidations", "stablecoin_supply": "onchain", "chain_tvl": "onchain"}

CATEGORIES = {  # shown name, always-on feeds that also cover it, what remains invisible
    "unlocks": ("Token unlocks", [], "NOT COVERED by a dedicated source. No free, verifiable unlock calendar was found; the known ones are paid. Only press headlines that mention an unlock are caught."),
    "governance": ("Governance decisions", [], "Forum discussion for the listed projects only. Binding on-chain votes are not read."),
    "projects": ("Project announcements", ["ethereum_blog", "bitcoincore", "status_solana", "status_hyperliquid"], "Software releases and status pages of major chains. Most top-100 projects have no source here."),
    "liquidations": ("Liquidations", [], "OKX only. This is a sample, not the whole market."),
    "onchain": ("On-chain flows", [], "Stablecoin supply and locked value per chain, as rough proxies. Exchange inflows and outflows are NOT COVERED; every known source is paid."),
    "security": ("Security incidents", ["coindesk", "cointelegraph", "status_exchanges"], "Large incidents usually appear within hours, not minutes."),
    "regulatory": ("Regulatory developments", ["sec_press", "fed_press"], "United States and United Kingdom official sources, plus press. Other regions through press only."),
}
OPTIONAL = {**{k: v[0] for k, v in OPTIONAL_RSS.items()}, **OPTIONAL_JSON}
