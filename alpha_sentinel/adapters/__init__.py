from .binance import Binance
from .coinbase import Coinbase
from .hyperliquid import Hyperliquid
from .kraken import Kraken

ADAPTERS = {a.venue: a for a in (Binance, Kraken, Coinbase, Hyperliquid)}
