# Watcher

Checks closed 5-minute candles for the configured pairs. GitHub Actions scans
on its five-minute schedule; `python watcher.py --loop` runs continuously and
checks at five-minute boundaries, shortly after each candle closes.
Forex, metals, and US100 data come from Yahoo Finance; crypto markets are
queried from Binance's USDT markets and displayed with USD pair names. US100
uses Yahoo's Nasdaq-100 index symbol as its market-data proxy. Push
notifications and dashboard entries contain only the pair name. Each configured
pair runs in its own process, and its matching signal is sent as soon as that
pair's data returns rather than waiting for the full watchlist scan. Processes
share the GitHub runner's CPU and network capacity; they do not get separate
servers. The watcher fetches up to 1,000 candles to find the newest close and
compare it with the saved cursor, but evaluates only that newest candle for an
alert. It sends only if the candle closed within the last five minutes. Older
missed signals and stale pending notifications are skipped, not delivered
later in a batch.
If the saved cursor is older than the available history, it logs that older
candles could not be recovered. Notifications are dispatched concurrently
with up to one worker per watchlist pair. Each message retries ntfy rate limits
independently; failed sends stay pending only while their candle is still
newest and fresh, including whether the high-priority message was already
delivered.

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

The service checks once per five-minute boundary for newly closed candles. It keeps
its state and alert log on the server; syncing those files back to GitHub Pages
requires separately configured Git write access.
