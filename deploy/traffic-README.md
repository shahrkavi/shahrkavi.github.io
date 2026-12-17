# Traffic database on the second Always Free instance

The traffic dataset (PostGIS) runs on its own VM. A 1 GB instance is too
tight for the app *and* a database, and Oracle Always Free includes a second
`VM.Standard.E2.1.Micro` (1 OCPU / 1 GB) — use it here. The app server
connects to the database over the OCI private network; PostGIS is never
exposed to the internet.

## 1. Instance and firewall

- Ubuntu 22.04/24.04, same VCN and subnet as the app server
  (private IPs in `10.0.0.0/24`; the app server is `10.0.0.31`).
- In the VCN security list / NSG, add exactly **one** ingress rule for this
  instance: TCP `5432`, source `10.0.0.31/32` (the app server's private IP).
  Do not open 5432 to `0.0.0.0/0`.
- SSH (22) can stay open for administration.

## 2. PostGIS with low-memory tuning

Install Docker (`apt install -y docker.io`), then run PostGIS with settings
sized for 1 GB RAM. `docker-compose.traffic.yml` in the repo root is the
local-development equivalent; this is the server variant.

```yaml
# /opt/shahrkavi-traffic/docker-compose.yml
services:
  traffic-postgis:
    image: postgis/postgis:16-3.4
    container_name: shahrkavi-traffic-postgis
    command:
      - postgres
      - -c shared_buffers=64MB
      - -c work_mem=4MB
      - -c maintenance_work_mem=32MB
      - -c effective_cache_size=256MB
      - -c max_connections=20
    environment:
      POSTGRES_DB: shahrkavi
      POSTGRES_USER: shahrkavi
      POSTGRES_PASSWORD: CHANGE_ME_strong_password
    ports:
      - "10.0.0.42:5432:5432"   # bind to this instance's private IP only
    volumes:
      - shahrkavi-traffic-postgres:/var/lib/postgresql/data
      - ./db/traffic/001_schema.sql:/docker-entrypoint-initdb.d/001_schema.sql:ro
    restart: unless-stopped
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U shahrkavi -d shahrkavi"]
      interval: 5s
      timeout: 5s
      retries: 20

volumes:
  shahrkavi-traffic-postgres:
```

Replace `10.0.0.42` with this instance's private IP, set a real password,
then `docker compose up -d`. The schema from `db/traffic/001_schema.sql` is
created automatically on first start.

## 3. Import the data

Copy these files from your machine to the DB instance (e.g. into
`/opt/shahrkavi-traffic/`):

- `db/traffic/001_schema.sql` (already mounted above)
- `db/traffic/002_import.sql`
- `manual_match.csv` (counter locations, ~370 KB)
- `data/traffic/*.csv` (the converted traffic CSVs, e.g.
  `iran_daily_traffic_gregorian.csv`)

Then import (schema is already applied by the container init, re-running is
harmless because the script uses `IF NOT EXISTS`):

```bash
docker exec -i shahrkavi-traffic-postgis psql -U shahrkavi -d shahrkavi \
    < db/traffic/001_schema.sql

# 002_import.sql uses \copy with relative paths - run psql from the
# directory that contains manual_match.csv and data/traffic/.
docker exec -i -w /import shahrkavi-traffic-postgis psql -U shahrkavi -d shahrkavi < db/traffic/002_import.sql
```

Note: `\copy` reads files on the *client* side, so with `docker exec` the
files must be visible inside the container. The simplest reliable approach is
to run psql from the host against the exposed port instead (psql streams the
file from the host):

```bash
apt install -y postgresql-client
psql "postgresql://shahrkavi:PASSWORD@10.0.0.42:5432/shahrkavi" -f db/traffic/001_schema.sql
psql "postgresql://shahrkavi:PASSWORD@10.0.0.42:5432/shahrkavi" -f db/traffic/002_import.sql
```

The bulk import line for the daily traffic table is commented at the bottom
of `002_import.sql` — uncomment it (and add the hourly equivalent if you
import `iran_hourly_traffic`) and adjust the CSV path to where you placed the
files.

## 4. Point the app server at the database

On the app server, edit `/opt/shahrkavi/fastapi/.env` and add:

```bash
TRAFFIC_DATABASE_URL=postgresql://shahrkavi:PASSWORD@10.0.0.42:5432/shahrkavi
```

Then restart and verify:

```bash
sudo systemctl restart shahrkavi
curl http://127.0.0.1:8000/healthz
```

Without `TRAFFIC_DATABASE_URL` the traffic endpoints return 503 and the rest
of the application works normally — this database is optional.

## Backups

Take a nightly dump on the DB instance (cron):

```bash
docker exec shahrkavi-traffic-postgis pg_dump -U shahrkavi -d shahrkavi \
    -Fc -f /tmp/traffic.dump
docker cp shahrkavi-traffic-postgis:/tmp/traffic.dump /backups/traffic-$(date +%F).dump
```

Copy the dumps off-box (e.g. OCI Object Storage, or `scp` to your machine).
Restoring is `pg_restore -U shahrkavi -d shahrkavi traffic.dump`.
