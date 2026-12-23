"""Download the public Binance history that research needs. See alpha_sentinel/market/history.py."""
from alpha_sentinel import config
from alpha_sentinel.market.history import fetch

if __name__ == "__main__":
    fetch(config.load().data_dir / "archive")
