# Ubuntu production deployment

The application is served across three subdomains from a single server:

| Subdomain | Content |
|-----------|---------|
| `shahrkavi.ir` | Landing page (static files from `front-page/`) |
| `data.shahrkavi.ir` | Data explorer + API (FastAPI backend) |
| `doc.shahrkavi.ir` | Dataset documentation (markdown rendered server-side) |

Nginx routes by `server_name` and systemd keeps the FastAPI service running.

## Quick setup: bootstrap script

On a fresh Ubuntu 22.04/24.04 server, `deploy/bootstrap.sh` automates steps
1–5 and 7 below (packages, swap, application user, venv, GEHistoricalImagery
binary, systemd service, Nginx site):

```bash
sudo git clone https://github.com/shahrkavi/shahrkavi.github.io.git /opt/shahrkavi
sudo bash /opt/shahrkavi/deploy/bootstrap.sh
```

The script is idempotent — safe to re-run at any time. When it finishes,
continue with step 6 (DNS) and step 8 (HTTPS).

## Oracle Cloud Always Free notes

The setup above is validated for an Always Free `VM.Standard.E2.1.Micro`
instance (1 OCPU / 1 GB RAM, Ubuntu 22.04/24.04):

- **Open the firewall in OCI.** Add ingress rules for TCP 22/80/443
  (source `0.0.0.0/0`) to the VCN security list / NSG attached to the
  instance. The Ubuntu OS firewall is inactive by default; if you enabled
  ufw, allow the same ports there.
- **Swap is not optional on 1 GB.** The bootstrap script adds a 2 GB swap
  file and sets `vm.swappiness=10`. Raster/GDAL jobs can exceed RAM and
  rely on it.
- **Memory guardrail.** The bootstrap sizes `MemoryMax`/`MemorySwapMax` from
  the installed RAM (850 MB on a 1 GB box, 8 GB on a 12 GB box) so an
  oversized job fails instead of taking the server down.
- **Traffic database on the second instance.** Always Free includes a second
  micro instance; run the PostGIS traffic database there (1 GB is too tight
  for app + database). See [`deploy/traffic-README.md`](traffic-README.md).
- **Updates** stay cheap: `git pull` + restart (see below). Cache and
  downloads are runtime data and regenerate, so the instance is rebuildable.

## Bing Maps key

The frontend basemap selector uses Bing tile endpoints. Create a Bing Maps
key, restrict it to the production hostname in the Bing Maps portal, then set
it in `js/config.js`:

```javascript
window.BING_MAPS_KEY = 'YOUR_BING_MAPS_KEY';
```

The key is visible to browsers by design, so domain restrictions are required.

## 1. Install system packages

Run on Ubuntu 22.04 or newer:

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip nginx git build-essential \
  gdal-bin libgdal-dev libgeos-dev libproj-dev proj-bin
```

## 2. Create the application user and transfer the project

Use Git, or transfer the project with `rsync` from the development machine:

```bash
sudo adduser --system --group --home /opt/shahrkavi shahrkavi
sudo mkdir -p /opt/shahrkavi
sudo chown -R shahrkavi:shahrkavi /opt/shahrkavi
sudo -u shahrkavi git clone YOUR_REPOSITORY_URL /opt/shahrkavi
```

Do not transfer `.env`, `.env.*`, `fastapi/.env/`, `fastapi/cache/`, or
`fastapi/downloads/`. The runtime directories are created on the server.

## 3. Install Python dependencies

```bash
sudo -u shahrkavi python3 -m venv /opt/shahrkavi/venv
sudo -u shahrkavi /opt/shahrkavi/venv/bin/pip install --upgrade pip
sudo -u shahrkavi /opt/shahrkavi/venv/bin/pip install -r /opt/shahrkavi/fastapi/requirements.txt
sudo -u shahrkavi mkdir -p /opt/shahrkavi/fastapi/cache /opt/shahrkavi/fastapi/downloads /opt/shahrkavi/fastapi/bin/cache
```

If deployment is from an archive instead of Git, copy the project into
`/opt/shahrkavi` and set ownership afterward:

```bash
sudo chown -R shahrkavi:shahrkavi /opt/shahrkavi
```

## 4. Configure environment values

```bash
sudo -u shahrkavi cp /opt/shahrkavi/fastapi/.env.example /opt/shahrkavi/fastapi/.env
sudo nano /opt/shahrkavi/fastapi/.env
```

Keep this file readable only by the service user:

```bash
sudo chmod 600 /opt/shahrkavi/fastapi/.env
```

## 5. Install and start systemd service

The service intentionally runs one worker because job queues and job state are
currently in process memory. Do not add `--workers 2` or more until the queue
is moved to a shared broker/database.

```bash
sudo cp /opt/shahrkavi/deploy/shahrkavi.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now shahrkavi
sudo systemctl status shahrkavi
curl http://127.0.0.1:8000/healthz
```

View logs with:

```bash
sudo journalctl -u shahrkavi -f
```

## 6. Configure DNS

Add A records at your DNS provider pointing to the server IP:

```
shahrkavi.ir        → <server-ip>
data.shahrkavi.ir   → <server-ip>
doc.shahrkavi.ir    → <server-ip>
```

## 7. Configure Nginx

Install `deploy/nginx.conf`, then install it:

```bash
sudo cp /opt/shahrkavi/deploy/nginx.conf /etc/nginx/sites-available/shahrkavi
sudo ln -s /etc/nginx/sites-available/shahrkavi /etc/nginx/sites-enabled/shahrkavi
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx
```

## 8. Enable HTTPS

After DNS propagates:

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d shahrkavi.ir -d www.shahrkavi.ir -d data.shahrkavi.ir -d doc.shahrkavi.ir
```

**Behind a CDN:** if you add an HTTP→HTTPS redirect, it must not swallow the
ACME challenge path. Keep `/.well-known/acme-challenge/` reachable on port 80
(location blocks, not a server-level `return 301`), otherwise
`certbot renew` silently fails at expiry time. Verify with
`certbot renew --dry-run` after every nginx change. When migrating the origin
to a new server, copy `/etc/letsencrypt/{live,archive,renewal}/<domain>` for a
zero-gap switch, then run `certbot renew --dry-run` on the new host and delete
stale lineages left over from other sites (`certbot delete --cert-name ...`).
If a CDN shows 504s for some client networks but not others right after an
origin change, purge the CDN cache / toggle the proxy — it is stale per-POP
edge state, not the server.

## Updating the application

```bash
sudo -u shahrkavi git -C /opt/shahrkavi pull --ff-only
sudo -u shahrkavi /opt/shahrkavi/venv/bin/pip install -r /opt/shahrkavi/fastapi/requirements.txt
sudo cp /opt/shahrkavi/deploy/shahrkavi.service /etc/systemd/system/shahrkavi.service
sudo systemctl daemon-reload
sudo systemctl restart shahrkavi
curl http://127.0.0.1:8000/healthz
```

The `shahrkavi.service` re-copy is required when the unit file changed:
systemd runs the installed copy in `/etc/systemd/system/`, not the repo copy.

**Cache busting:** every local JS/CSS reference carries a `?v=YYYYMMDD[letter]`
query (in `index.html`, `processing.html`, and `front-page/index.html`). When a
deploy changes any file under `js/`, `css/`, or `front-page/assets/`, bump the
`?v=` value on **all** of those references in the same commit — a changed file
under an unchanged URL is served stale from browser caches and is invisible to
users. (Letter suffix, e.g. `20261227b`, for a second frontend deploy the same
day.)

The `fastapi/cache/` and `fastapi/downloads/` directories are runtime data and
should not be removed during updates. Downloadable files are automatically
expired after four hours.

## OSM Overpass (project instance)

OSM queries are served by the project's own Overpass instance with the Iran
extract, running on the legacy laptop server (`overpass-iran` container,
data updated daily):

- **Public URL (for QGIS, QuickOSM, JOSM, …):**
  `https://overpass.shahrkavi.ir/api/interpreter`
  (ArvanCloud-proxied → the laptop's nginx → `127.0.0.1:12345`, rate-limited
  at the origin to 30 req/min per IP; Arvan caches nothing on this route —
  `X-Cache: BYPASS`.)
- **App mirror order** (`/opt/shahrkavi/fastapi/.env` on khodemoon):
  `OVERPASS_URLS` = tunnel instance first (`http://127.0.0.1:12345/api/interpreter`
  via `traffic-db-tunnel.service`), then public mirrors (dresel.asia, nextgis,
  private.coffee, overpass-api.de); `OVERPASS_PROJECT_URL` = the public URL
  above as an extra fallback. All are env-overridable without redeploying.
- The tunnel on khodemoon forwards two ports from the laptop: `5433`
  (PostgreSQL) and `12345` (Overpass). Renewal of the `overpass.shahrkavi.ir`
  TLS cert is certbot/nginx-managed on the laptop.
