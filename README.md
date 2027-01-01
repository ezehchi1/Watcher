# Watcher

Checks closed 5-minute, 15-minute, and 1-hour candles for the configured
symbols. GitHub Actions scans on its five-minute schedule. For continuous local
polling at five-minute boundaries, run `python watcher.py --loop`. The watchlist
retains the configured forex pairs, metals, and US100, plus crypto pairs
ETHUSD, XRPUSD, TONUSD, BTCUSD, and SUIUSD. Forex, metals, and US100 data come
from Yahoo Finance; the selected crypto markets use Binance USDT markets and
are displayed with USD pair names. US100 uses Yahoo's Nasdaq-100 index symbol
as its market-data proxy.

Each symbol runs in its own process and checks its configured timeframes with
independent saved cursors. Minor-priority notifications identify the symbol,
direction, and timeframe, for example `ETHUSD BULL (15m)`. Processes share the
GitHub runner's CPU and network capacity; they do not get separate servers.
For each symbol/timeframe, the watcher evaluates only the newest closed candle
and sends only if it closed within that timeframe's duration. Older missed
signals and stale pending notifications are skipped, not delivered later in a
batch. Failed sends stay pending only while the same candle remains newest and
fresh.

Pattern 1 detects a body-only reversal around the close of the nearest pullback
candle (the same level as the open of the first candle continuing away from
that pullback). After a bullish pullback, bearish continuation closes must stay
below this level; a final bullish candle triggers whether its close crosses
that level or remains below it. Sell setups mirror those colors and levels.
Pattern 2 confirms when a reversal
candle closes beyond the relevant open of the preceding consecutive
opposite-color pullback candles. It requires at least one pullback candle and
has no maximum count.

GitHub Actions controls when scheduled runs are started. The workflow cannot
reboot or force GitHub's scheduler to start a delayed run sooner.

## Always-on Linux server

The `deploy/watcher.service` unit expects the repository at `/opt/watcher` and
a Linux service account named `watcher`. Install the repository and service
unit:

```sh
sudo useradd --system --user-group --home-dir /opt/watcher --no-create-home --shell /usr/sbin/nologin watcher
sudo git clone https://github.com/ezehchi1/Watcher.git /opt/watcher
sudo chown -R watcher:watcher /opt/watcher
sudo cp /opt/watcher/deploy/watcher.service /etc/systemd/system/watcher.service
sudo systemctl daemon-reload
```

Keep the GitHub schedule active while preparing the server. Once ready, disable
the `schedule` trigger in `.github/workflows/watch.yml` and push that change.
After any in-progress Actions run finishes, start the service:

```sh
sudo systemctl enable --now watcher
sudo systemctl status watcher
sudo journalctl -u watcher -f
```

The service checks once per five-minute boundary for newly closed candles. It
keeps its state and alert log on the server; syncing those files back to GitHub
Pages requires separately configured Git write access.
