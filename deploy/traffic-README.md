# Traffic database (remote, on the legacy server)

The TRAFFIC_COUNTER PostGIS database lives on the **legacy server**
(`37.148.42.56` / `mail.shahrkavi.ir`, SSH on port 40000) inside its systemd
PostgreSQL 18 — **port 5433, localhost-only**. The app server (khodemoon)
reaches it over a persistent **SSH tunnel**; the database is never exposed to
the internet.

```
[app on khodemoon] --SSH tunnel--> [127.0.0.1:5433 on legacy] --unix--> [PostgreSQL 18 + PostGIS]
   TRAFFIC_DATABASE_URL                  traffic-db-tunnel.service          database shahrkavi
   postgresql://shahrkavi_ro:…@          ssh -N -L 127.0.0.1:5433:          schema traffic
   127.0.0.1:5433/shahrkavi              127.0.0.1:5433 (port 40000)
```

## Data (schema `traffic`, database `shahrkavi`)

| Object | Contents |
|---|---|
| `traffic.manual_match` | 3,276 counter locations (PostGIS `geometry(Point,4326)`, GiST index) |
| `traffic.iran_daily_traffic` | ~8.8 M daily records (2016-03 → 2026-09) |
| `traffic.iran_hourly_traffic` | ~258 M hourly records (2016-03 → 2026-09, ~74 GB) |
| `traffic.counter_daily_records` | convenience view (not used by the app) |

Note: the full hourly table is too large to ever host on khodemoon (74 GB vs
the free-tier disk quota) — that is exactly why the database stays remote.

## App access (least privilege)

- Role `shahrkavi_ro`: `LOGIN`, `USAGE` on schema `traffic`, `SELECT` on all
  tables — nothing else. Password stored in
  `/root/.traffic_db_ro_password` (legacy side: `ALTER ROLE shahrkavi_ro …`).
- `/opt/shahrkavi/fastapi/.env` on khodemoon:
  `TRAFFIC_DATABASE_URL=postgresql://shahrkavi_ro:PASSWORD@127.0.0.1:5433/shahrkavi`
- Without `TRAFFIC_DATABASE_URL` the traffic endpoints return 503 and the rest
  of the application works normally — this database is optional.

## Tunnel (khodemoon)

`/etc/systemd/system/traffic-db-tunnel.service` — runs as user `shahrkavi` with
key `/opt/shahrkavi/.ssh/traffic_tunnel` (ed25519, authorized for `emad` on the
legacy server), `Restart=always`, `ServerAliveInterval=30`, so it survives
reboots and network blips.

```bash
systemctl status traffic-db-tunnel     # health
ss -tln | grep 5433                    # local listener
journalctl -u traffic-db-tunnel -e     # connection log
```

## Operations

- **Both boxes must boot** for traffic features to work; everything else on the
  site is independent of this link.
- Latency khodemoon ↔ legacy ≈ 160 ms: searches are single queries (fine);
  very large exports stream over the link and take proportionally longer.
- Restarting the app after `.env` changes: `systemctl restart shahrkavi`.

## Backups (source of truth = legacy server)

Nightly dump on the legacy server (cron):

```bash
sudo -u postgres pg_dump -d shahrkavi -n traffic -Fc -f /backups/traffic-$(date +%F).dump
```

Copy the dumps off-box regularly. Restore with
`pg_restore -d shahrkavi -n traffic traffic.dump`.
A monthly sanity check is worthwhile: the app server keeps no copy of this data.

## History

The original design (2025) ran PostGIS on a second Always Free micro instance
over the OCI private network. That instance is gone; since 2026-12 the database
is served from the legacy server over an SSH tunnel (this document).
