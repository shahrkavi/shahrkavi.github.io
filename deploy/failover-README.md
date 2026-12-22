# shahrkavi failover — hot standby on the laptop

The laptop server (`37.148.42.56`, SIM/static IP) runs a **live standby** of the
shahrkavi site so the DNS can be switched there whenever khodemoon
(`92.5.55.248`) has problems. Both boxes serve the identical stack from the
same git main.

## Architecture

```
public -> ArvanCloud -> origin IP (switchable)
                        ├─ 92.5.55.248   khodemoon (production)
                        └─ 37.148.42.56  laptop (hot standby)
                             = ZMI 4G modem (WAN IP, static SIM)
                               └─ WiFi LAN 192.168.21.0/24
                                  └─ laptop "mail" 192.168.21.100 (DHCP reservation)
```

- **App**: systemd `shahrkavi.service` on `127.0.0.1:8008`, current git main.
- **nginx**: `sites-enabled/shahrkavi` serves shahrkavi.ir / www / data / doc,
  proxying to `:8008`. Origin TLS uses the `data.shahrkavi.ir` lineage whose
  SANs cover all four names (valid to 2027-02-07; deliberately NOT renewed
  while DNS is away — Arvan terminates public TLS at the edge and does not
  verify the origin cert).
- **Traffic DB**: the laptop's *local* PostgreSQL (`127.0.0.1:5433`) — during
  failover this path is faster than production's SSH tunnel.
- **Overpass**: the laptop's *local* `overpass-iran` container
  (`127.0.0.1:12345`).
- **`.env`**: the same file works on both boxes (all service URLs are
  `127.0.0.1` on each). Keep them in sync manually when secrets change.

## Network (ZMI 4G modem, since 2026-12-21)

The laptop sits behind the modem's NAT on WiFi. The modem (`192.168.21.1`,
admin password in the ops notes) has:

- **DHCP reservation**: `90:2e:1c:bf:4b:9a` -> `192.168.21.100` (the laptop)
- **Port forwarding** (all TCP -> `192.168.21.100`):
  `25:587` (web+mail), `993:995` (mail TLS), `8081` (telegram-bot-api),
  `40000` (SSH + khodemoon tunnel). Not forwarded: 22, 8082.
- The modem's WAN IP is the SIM's static `37.148.42.56` — Arvan origins and
  the khodemoon tunnel target stay unchanged.
- **Hairpin NAT does not work** on this modem: testing `--resolve ...:37.148.42.56`
  from a LAN-side machine fails by design. Test the standby from outside
  (e.g. khodemoon).
- After any modem/network change, restart the tunnel on khodemoon
  (`systemctl restart traffic-db-tunnel`): its SSH connect can stay wedged
  forever through the WARP route while the path is down, and systemd sees
  no failure to restart on.

## Keeping it live

`/usr/local/bin/shahrkavi-sync.sh` runs from `/etc/cron.d/shahrkavi-sync`
**every 10 minutes**: `git pull --ff-only` → if changed: refresh venv
requirements + `systemctl restart shahrkavi`. Silent when up to date; logs
updates/failures to `/var/log/shahrkavi-sync.log` (logrotated weekly).

## Failover procedure

1. **ArvanCloud panel** (zone `shahrkavi.ir`) → DNS records → for each of
   `shahrkavi.ir`, `www`, `data`, `doc`: change the origin/server address from
   `92.5.55.248` to `37.148.42.56`. (Records stay proxied — edge TLS is
   unaffected; no propagation wait.)
2. Verify:
   ```bash
   curl https://data.shahrkavi.ir/healthz
   curl https://shahrkavi.ir/
   curl -X POST https://data.shahrkavi.ir/traffic-counters/search -d @body.json
   ```
3. Done. Note the SIM bandwidth limits very large downloads (Landsat/GEH
   GeoTIFFs) while in failover mode.

## Fail-back

Restore the origin address `92.5.55.248` on the same four records. The standby
keeps syncing, so it stays ready for the next event.

## Test the standby without switching DNS (any time)

From **outside** the modem's LAN (e.g. khodemoon — hairpin NAT is not
supported by the modem):

```bash
curl --resolve data.shahrkavi.ir:443:37.148.42.56 https://data.shahrkavi.ir/healthz
```

## Notes

- If the zone ever moves to direct/gray DNS, issue a real cert on the laptop
  first: `certbot --nginx -d data.shahrkavi.ir -d shahrkavi.ir -d www.shahrkavi.ir
  -d doc.shahrkavi.ir` (renewals then require DNS to point at the laptop).
- Pre-migration local edits on the laptop live in `git stash`:
  `standby-sync-2026-12-21`.
- Optional next step: a laptop-side health check of khodemoon with a Telegram
  alert (no automatic switching — the flip stays deliberate).
