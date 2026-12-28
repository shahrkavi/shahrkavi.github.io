"""Sentinel-5P Level-2 (NetCDF) — standard scene flow.

Scene model: one orbit pass = one scene (like a Landsat granule); the gas
products (NO2, SO2, O3, CO, CH4, HCHO) are its "bands". The download popup
offers each band's raw NetCDF on Microsoft's servers plus a georeferenced
GeoTIFF; the process tab grids/merges/crops the selected bands through the
queued job system onto the processing page.

Granule selection: a pass may carry one full-orbit OFFL file per band or
many short NRTI segments. The best processing mode wins (OFFL final
quality first); for segmented granules only the segments covering the
requested area are used, so live (recent) passes grid the right swath.

Reading data: variables are pulled from the remote granules with GDAL
``/vsicurl`` range reads (sub-second per array on Linux) — the full-orbit
files are 0.6-1 GB and are never downloaded wholesale. Where /vsicurl is
unavailable (Windows dev kernels), a resumable streaming download with
retries is used instead.

Output contract for every produced raster: EPSG:4326 with a real affine
transform, a nodata value, a band description, and at least one valid pixel
(an all-nodata grid is never written; the job reports it instead).
"""

import re
import tempfile
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import rasterio
import requests
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from jobqueue import JobQueue
from landsat import (STAC_BASE_URL, fetch_all_stac_items, sign_asset_url,
                     stac_request, _get_http_session)
from pc_common import VSICURL_ENV

router = APIRouter()
DOWNLOAD_DIR = Path(__file__).resolve().parent / "downloads"

JOBS = JobQueue(lambda job_id, payload: _run_job(job_id, payload), "s5p-worker")

S5P_COLLECTION = "sentinel-5p-l2-netcdf"
SEARCH_LIMIT = 100
DEFAULT_LIMIT = 25
METRIC_WORKERS = 6

# The main gas products ("bands"). Verified against the published granules.
S5P_BANDS = ["no2", "so2", "o3", "co", "ch4", "hcho"]

BAND_LABELS = {
    "no2": "دی‌اکسید نیتروژن (NO₂)",
    "so2": "دی‌اکسید گوگرد (SO₂)",
    "o3": "ازن کل (O₃)",
    "co": "مونوکسید کربن (CO)",
    "ch4": "متان (CH₄)",
    "hcho": "فرمالدهید (HCHO)",
}

# Main variable per band (first with data wins), probe-verified names only.
BAND_VARIABLES = {
    "no2": ["nitrogendioxide_tropospheric_column"],
    "so2": ["sulfurdioxide_total_vertical_column"],
    "o3": ["ozone_total_vertical_column"],
    "co": ["carbonmonoxide_total_column", "carbonmonoxide_total_column_corrected"],
    "ch4": ["methane_mixing_ratio", "methane_mixing_ratio_bias_corrected"],
    "hcho": ["formaldehyde_tropospheric_vertical_column"],
}

# Cloud-fraction sources inside a gas granule (for the cloud-coverage
# slider), most specific first. CO granules carry none -> fail open.
CLOUD_VARIABLES = [
    "SUPPORT_DATA/INPUT_DATA/cloud_fraction_crb",
    "SUPPORT_DATA/INPUT_DATA/cloud_fraction_VIIRS_NIR_IFOV",
]

# netCDF default fill for float32; also the output nodata value.
NC_FILL = 9.969209968386869e36
PASS_ID_RE = re.compile(r"^S5P_ORBIT_(\d+)_(\d{8})$")
# OFFL/RPRO granules cover the whole orbit; NRTI arrives as short segments.
MODE_RANK = {"OFFL": 3, "RPRO": 2, "NRTI": 1}
FULL_ORBIT_RANK = 2

# Per-pass search metrics (cloud %, valid coverage) must never hold up a
# search: they run under a hard wall-clock budget and any pass left unmeasured
# is returned unfiltered (fail open). Metric reads never fall back to
# downloading a whole granule.
METRIC_BUDGET = 12.0  # seconds
DISCOVERY_BUDGET = 25.0  # seconds for the STAC pass-discovery query
DISCOVERY_LIMIT = 500  # items fetched to find passes (one product only)
DISCOVERY_PRODUCT = "no2"

# Repeat searches (especially retries right after a hiccup) return from a
# short-lived cache instead of re-querying the catalog.
_SEARCH_CACHE: Dict[str, tuple] = {}
_SEARCH_CACHE_LOCK = threading.Lock()
SEARCH_CACHE_TTL = 600.0  # seconds

_GEO_TIFF_SEMAPHORE = threading.Semaphore(2)
_METRICS_CACHE: Dict[str, tuple] = {}
_METRICS_CACHE_LOCK = threading.Lock()
_METRICS_CACHE_MAX = 2000

NET_ERR_MSG = "دریافت فایل از سرور مایکروسافت ناموفق بود (قطع اتصال)؛ لطفاً دوباره تلاش کنید"


class ProcessRequest(BaseModel):
    """Standard processing request (same shape as /landsat/process)."""
    scene_id: Optional[str] = None
    scene_ids: List[str] = Field(default_factory=list)
    dataset: str
    process_type: str = "crop"
    bounds: Optional[Dict[str, float]] = None  # north, south, east, west
    bands: List[str] = Field(default_factory=list)

    def model_post_init(self, __context):
        if not self.scene_ids and self.scene_id:
            self.scene_ids = [self.scene_id]
        self.scene_ids = [s.strip() for s in self.scene_ids if s and s.strip()]
        if not self.scene_ids:
            raise ValueError("حداقل یک صحنه لازم است")


def _validate_bounds(north: float, south: float, east: float, west: float) -> None:
    if north <= south or east <= west:
        raise HTTPException(status_code=400, detail="محدوده جغرافیایی نامعتبر است")


def _humanize_error(error: Exception) -> str:
    """Turn raw transport exceptions into an actionable message."""
    if isinstance(error, (RuntimeError, ValueError)):
        return str(error)
    text = str(error)
    lowered = text.lower()
    if ("incompleteread" in lowered or "connection broken" in lowered
            or "chunkedencoding" in lowered or "connection reset" in lowered):
        return NET_ERR_MSG
    if "timed out" in lowered or "timeout" in lowered:
        return "زمان اتصال به سرور مایکروسافت به پایان رسید؛ لطفاً دوباره تلاش کنید"
    return "خطای غیرمنتظره در پردازش: " + text[:200]


# === Remote granule reading ===

class _GranuleReader:
    """Reads //PRODUCT variables of a remote NetCDF granule.

    Primary path is GDAL ``/vsicurl`` range reads (retried on transient
    errors). Where that is unavailable or persistently failing, fall back
    to a resumable streaming download (full-orbit files are ~0.7 GB, so the
    download resumes from the last byte written after a broken connection).
    """

    def __init__(self, href: str, allow_download_fallback: bool = True):
        self.href = sign_asset_url(href)
        self.allow_fallback = allow_download_fallback
        self.mode = "vsicurl"
        self.tmp: Optional[Path] = None
        self.read_error: Optional[Exception] = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.tmp:
            try:
                self.tmp.unlink()
            except OSError:
                pass
        return False

    # -- resumable download -------------------------------------------------
    def _download(self) -> None:
        import os
        session = _get_http_session()
        fd, name = tempfile.mkstemp(suffix=".nc")
        os.close(fd)
        self.tmp = Path(name)
        offset = 0
        last_error: Optional[Exception] = None
        for attempt in range(4):
            try:
                headers = {"Range": f"bytes={offset}-"} if offset else {}
                with session.get(self.href, stream=True, timeout=(20, 120),
                                 headers=headers) as response:
                    response.raise_for_status()
                    # 206 = resumed where we left off; 200 = server ignored
                    # the range -> restart from scratch.
                    if offset and response.status_code != 206:
                        offset = 0
                    mode = "ab" if offset else "wb"
                    with open(self.tmp, mode) as handle:
                        for chunk in response.iter_content(chunk_size=1 << 20):
                            if chunk:
                                handle.write(chunk)
                                offset += len(chunk)
                self.mode = "download"
                return
            except (requests.RequestException, OSError) as exc:
                last_error = exc
                time.sleep(min(2 ** attempt, 15))
        self.read_error = last_error
        try:
            if self.tmp:
                self.tmp.unlink()
        except OSError:
            pass
        self.tmp = None
        raise RuntimeError(NET_ERR_MSG)

    # -- reads --------------------------------------------------------------
    @staticmethod
    def _read_uri(uri: str) -> np.ndarray:
        with rasterio.open(uri) as ds:
            return ds.read(1)

    def read(self, sub: str) -> Optional[np.ndarray]:
        """Read a variable by its path below //PRODUCT (None if absent)."""
        if self.mode != "download":
            last: Optional[Exception] = None
            for attempt in range(3):
                try:
                    uri = f'netcdf:"/vsicurl/{self.href}"://PRODUCT/{sub}'
                    with rasterio.Env(**VSICURL_ENV):
                        return self._read_uri(uri)
                except Exception as exc:  # rasterio raises many types
                    last = exc
                    if attempt < 2:
                        time.sleep(1 + attempt)
            if not self.allow_fallback:
                self.read_error = last
                return None
            try:
                self._download()
            except Exception as exc:
                self.read_error = exc
                return None
        try:
            uri = f'netcdf:"{self.tmp}"://PRODUCT/{sub}'
            return self._read_uri(uri)
        except Exception as exc:
            self.read_error = exc
            return None


def _valid_mask(data: Optional[np.ndarray]) -> Optional[np.ndarray]:
    if data is None:
        return None
    arr = np.asarray(data, dtype="float64")
    return np.isfinite(arr) & (np.abs(arr) < 1e30)


def _bbox_intersects(bbox, bounds: Tuple[float, float, float, float]) -> bool:
    if not bbox or len(bbox) != 4:
        return True  # unknown footprint -> keep
    west, south, east, north = bounds
    return not (bbox[2] < west or bbox[0] > east or bbox[3] < south or bbox[1] > north)


def _pass_metrics(href: str, bounds: Tuple[float, float, float, float]) -> Tuple[Optional[float], Optional[float]]:
    """(cloud fraction %, valid-data coverage %) of a granule over the AOI.

    Both are None when the granule cannot be read (fail open: the row is kept
    and unfiltered). Coverage is 0.0 when no pixels fall inside the AOI.
    """
    cache_key = f"{href}|{bounds[0]:.2f},{bounds[1]:.2f},{bounds[2]:.2f},{bounds[3]:.2f}"
    with _METRICS_CACHE_LOCK:
        cached = _METRICS_CACHE.get(cache_key)
    if cached is not None:
        return cached

    cloud_pct = None
    coverage_pct = None
    try:
        # Metric reads must stay cheap: no fallback to downloading the whole
        # granule if range reads fail (fail open instead).
        with _GranuleReader(href, allow_download_fallback=False) as reader:
            lat = reader.read("latitude")
            lon = reader.read("longitude")
            if lat is None or lon is None:
                return None, None
            west, south, east, north = bounds
            inside = (lon >= west) & (lon <= east) & (lat >= south) & (lat <= north)
            inside &= np.isfinite(lat) & np.isfinite(lon)
            total_inside = int(inside.sum())
            if total_inside == 0:
                coverage_pct = 0.0
            else:
                for var in CLOUD_VARIABLES:
                    data = reader.read(var)
                    valid = _valid_mask(data)
                    if valid is not None:
                        values = np.asarray(data, dtype="float64")[inside & valid]
                        if values.size:
                            cloud_pct = round(float(values.mean()) * 100, 1)
                        break
                for var in BAND_VARIABLES.get("no2", []):
                    data = reader.read(var)
                    valid = _valid_mask(data)
                    if valid is not None:
                        coverage_pct = round(100 * float((inside & valid).sum()) / total_inside, 1)
                        break
    except Exception:
        pass

    result = (cloud_pct, coverage_pct)
    if cloud_pct is not None or coverage_pct is not None:
        # Never cache fail-open results: a transient read problem would
        # otherwise be remembered as "no data" for the whole cache TTL.
        with _METRICS_CACHE_LOCK:
            if len(_METRICS_CACHE) >= _METRICS_CACHE_MAX:
                _METRICS_CACHE.clear()
            _METRICS_CACHE[cache_key] = result
    return result


# === Pass model ===
# A "pass" is one orbit crossing: the gas granules of the same orbit and day.
# Recent passes arrive as many short NRTI segments per band; final processing
# (OFFL/RPRO) replaces them with one full-orbit file per band. All candidates
# are kept and the right ones for an area are chosen at use time.

def _discovery_items(body: dict, max_items: int) -> List[dict]:
    """STAC items under a wall-clock budget.

    Returns whatever pages arrived before DISCOVERY_BUDGET expires (possibly
    empty on a bad link) instead of letting one slow query push the whole
    search past the gateway timeout.
    """
    session = _get_http_session()
    items: List[dict] = []
    seen = set()
    request_url = f"{STAC_BASE_URL}/search"
    request_body = dict(body)
    request_body["limit"] = min(max_items, 250)
    deadline = time.time() + DISCOVERY_BUDGET
    while request_url and len(items) < max_items:
        remaining = deadline - time.time()
        if remaining <= 2:
            break
        try:
            response = session.post(
                request_url, json=request_body,
                timeout=(10, min(25.0, remaining)),
                headers={"Accept": "application/geo+json, application/json"},
            )
            response.raise_for_status()
            page = response.json()
        except Exception:
            break
        for feature in page.get("features", []):
            feature_id = feature.get("id")
            if feature_id and feature_id not in seen:
                seen.add(feature_id)
                items.append(feature)
        next_link = next(
            (link for link in page.get("links", []) if link.get("rel") == "next"),
            None,
        )
        if not next_link or len(items) >= max_items:
            break
        request_url = next_link.get("href")
        if str(next_link.get("method", "GET")).upper() == "POST":
            request_body = next_link.get("body") or request_body
    return items

def _mode_rank(item: dict) -> int:
    props = item.get("properties") or {}
    return MODE_RANK.get(str(props.get("s5p:processing_mode", "NRTI")), 1)


def _group_passes(items: List[dict]) -> List[dict]:
    passes: Dict[str, dict] = {}
    for item in items:
        props = item.get("properties") or {}
        product = str(props.get("s5p:product_name", "")).lower()
        if product not in S5P_BANDS:
            continue
        orbit = props.get("sat:absolute_orbit")
        start = props.get("start_datetime") or props.get("datetime") or ""
        if orbit is None or not start:
            continue
        day = start[:10].replace("-", "")
        pass_id = f"S5P_ORBIT_{orbit}_{day}"
        entry = passes.setdefault(pass_id, {
            "id": pass_id, "orbit": orbit, "date": start[:10],
            "start_datetime": start, "end_datetime": props.get("end_datetime") or start,
            "granules": {}, "bbox": None,
        })
        candidates = entry["granules"].setdefault(product, [])
        if not any(c.get("id") == item.get("id") for c in candidates):
            candidates.append(item)
        bbox = item.get("bbox")
        if bbox and len(bbox) == 4:
            if entry["bbox"] is None:
                entry["bbox"] = list(bbox)
            else:
                b = entry["bbox"]
                entry["bbox"] = [min(b[0], bbox[0]), min(b[1], bbox[1]),
                                 max(b[2], bbox[2]), max(b[3], bbox[3])]
        entry["end_datetime"] = max(entry["end_datetime"], props.get("end_datetime") or start)
    return sorted(passes.values(), key=lambda p: p["start_datetime"], reverse=True)


def _select_granules(entry: dict, band: str,
                     bounds: Optional[Tuple[float, float, float, float]] = None) -> List[dict]:
    """Granules of a band to use for an area: best mode wins; for segmented
    (NRTI) granules only the segments covering the area are returned."""
    items = entry["granules"].get(band) or []
    if not items:
        return []
    top_rank = max(_mode_rank(item) for item in items)
    top = [item for item in items if _mode_rank(item) == top_rank]
    if top_rank >= FULL_ORBIT_RANK:
        return top[:1]  # one full-orbit file covers the whole pass
    if bounds:
        hits = [item for item in top if _bbox_intersects(item.get("bbox"), bounds)]
        return hits or top
    return top


def _resolve_pass(pass_id: str) -> dict:
    """Resolve a pass id back to its per-band STAC items (stateless)."""
    match = PASS_ID_RE.match(pass_id)
    if not match:
        raise HTTPException(status_code=400, detail="شناسه صحنه Sentinel-5P نامعتبر است")
    orbit, day = match.group(1), match.group(2)
    day_iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"

    body = {
        "collections": [S5P_COLLECTION],
        "limit": SEARCH_LIMIT,
        "filter": {"op": "and", "args": [
            {"op": "=", "args": [{"property": "sat:absolute_orbit"}, int(orbit)]},
            {"op": "in", "args": [{"property": "s5p:product_name"}, S5P_BANDS]},
        ]},
        "filter-lang": "cql2-json",
        "datetime": f"{day_iso}T00:00:00Z/{day_iso}T23:59:59Z",
    }
    items, _ = fetch_all_stac_items(body, SEARCH_LIMIT)
    for entry in _group_passes(items):
        if entry["id"] == pass_id:
            return entry
    raise HTTPException(status_code=404, detail="صحنه Sentinel-5P یافت نشد")


def _pass_scene(entry: dict, bounds: Tuple[float, float, float, float],
                cloud_pct: Optional[float], coverage_pct: Optional[float]) -> dict:
    bbox = entry["bbox"] or [0, 0, 0, 0]
    lng = (bbox[0] + bbox[2]) / 2 if len(bbox) == 4 else 0
    lat = (bbox[1] + bbox[3]) / 2 if len(bbox) == 4 else 0

    footprint = []
    for candidates in entry["granules"].values():
        for item in candidates:
            geom = item.get("geometry") or {}
            coords = geom.get("coordinates") or [[]]
            if coords:
                ring = coords[0][0] if geom.get("type") == "MultiPolygon" else coords[0]
                for coord in ring or []:
                    if len(coord) >= 2:
                        footprint.append({"lat": coord[1], "lng": coord[0]})
            break
        if footprint:
            break

    west, south, east, north = bounds
    if len(bbox) == 4:
        inter = max(0.0, min(bbox[2], east) - max(bbox[0], west)) * \
            max(0.0, min(bbox[3], north) - max(bbox[1], south))
        aoi = (east - west) * (north - south)
        bbox_cover = round(100 * inter / aoi, 1) if aoi else 0
    else:
        bbox_cover = 0

    return {
        "id": entry["id"],
        "satellite": "Sentinel-5P L2",
        "satelliteCode": "S5P",
        "fullName": f"Sentinel-5P TROPOMI (مدار {entry['orbit']})",
        "resolution": "حدود ۵.۵ کیلومتر",
        "date": entry["date"],
        "cloudCover": int(round(cloud_pct)) if cloud_pct is not None else 0,
        "cloudCategory": "high" if (cloud_pct or 0) > 50 else "mid" if (cloud_pct or 0) > 20 else "low",
        "lat": round(lat, 4),
        "lng": round(lng, 4),
        "footprint": footprint,
        "thumbnail": "",
        "tilejson": "",
        "path": str(entry["orbit"]),
        "row": f"{len(S5P_BANDS)} باند",
        "size": "نامشخص",
        "quality": "10.0",
        "coveragePercent": coverage_pct if coverage_pct is not None else bbox_cover,
        # Pass discovery runs on one product; the real per-band files are
        # resolved at download/process time.
        "bands": list(S5P_BANDS),
    }


# === Grid/merge/crop engine ===

def _grid_variable(entries: List[Tuple[str, str]],  # (href, band) granules
                   bounds: Tuple[float, float, float, float]) -> Optional[Tuple[np.ndarray, "rasterio.Affine", int]]:
    """Grid the main variable of the given granules onto an EPSG:4326 grid.

    The output resolution follows the ground-pixel spacing of the data (and
    each sample is splatted over its 2x2 neighbourhood), so the result is a
    continuous raster instead of a lattice of isolated pixel centers.

    Returns (grid, transform, valid_count), or None when the data is validly
    read but holds nothing over the area. Raises RuntimeError when nothing
    could be READ at all (network), so that is never mistaken for empty data.
    """
    west, south, east, north = bounds

    # Collect (lat, lon, candidate variables) per granule first; the grid
    # resolution is derived from the actual ground-pixel spacing. Reads run
    # in parallel — a whole scene may carry many NRTI segments.
    samples = []
    read_ok = 0
    read_failed = 0

    def _read_granule(entry):
        href, band = entry
        with _GranuleReader(href) as reader:
            lat = reader.read("latitude")
            lon = reader.read("longitude")
            if lat is None or lon is None:
                return None
            candidates = []
            for var in BAND_VARIABLES.get(band, []):
                data = reader.read(var)
                valid = _valid_mask(data)
                if valid is not None:
                    candidates.append((np.asarray(data, dtype="float64"), valid))
            if not candidates:
                return None
            return (np.asarray(lat), np.asarray(lon), candidates)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(_read_granule, entries):
            if result is None:
                read_failed += 1
            else:
                read_ok += 1
                samples.append(result)

    if read_ok == 0 and read_failed > 0:
        raise RuntimeError(NET_ERR_MSG)
    if not samples:
        return None

    # Native ground-pixel spacing (~3.5-5.5 km for TROPOMI): never grid
    # finer than the data, and cap the grid at 2000 cells per side.
    lat0, lon0, _ = samples[0]
    dlat = float(np.median(np.abs(np.diff(lat0, axis=0)))) if lat0.shape[0] > 1 else 0.0
    dlon = float(np.median(np.abs(np.diff(lon0, axis=1)))) if lon0.shape[1] > 1 else 0.0
    spacing = max(dlat, dlon, 0.005)
    res = max(spacing, (east - west) / 2000, (north - south) / 2000)
    width = max(1, int(round((east - west) / res)))
    height = max(1, int(round((north - south) / res)))
    transform = rasterio.Affine(res, 0.0, west, 0.0, -res, north)

    sums = np.zeros((height, width), dtype="float64")
    counts = np.zeros((height, width), dtype="uint32")

    placements = []
    for lat, lon, candidates in samples:
        rows = np.floor((north - lat) / res).astype("int64")
        cols = np.floor((lon - west) / res).astype("int64")
        inside = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)
        inside &= np.isfinite(lat) & np.isfinite(lon)
        for data, valid in candidates:
            use = inside & valid
            if not use.any():
                continue  # try the fallback variable
            placements.append((rows[use], cols[use], data[use]))
            break

    # Phase 1: each ground pixel keeps its exact value in its own cell.
    for rr, cc, values in placements:
        np.add.at(sums, (rr, cc), values)
        np.add.at(counts, (rr, cc), 1)

    # Phase 2: fill only the interior gaps (empty cells with strong
    # neighbourhood support) with the mean of their filled neighbours.
    # Sampled values are never modified.
    filled = counts > 0
    cell_avg = np.where(filled, sums / np.maximum(counts, 1), 0.0)
    neigh_sum = np.zeros((height, width), dtype="float64")
    neigh_cnt = np.zeros((height, width), dtype="uint8")
    for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
        src_sum = cell_avg[max(0, -dr):height - max(0, dr), max(0, -dc):width - max(0, dc)]
        src_cnt = filled[max(0, -dr):height - max(0, dr), max(0, -dc):width - max(0, dc)]
        dst_sum = neigh_sum[max(0, dr):height - max(0, -dr), max(0, dc):width - max(0, -dc)]
        dst_cnt = neigh_cnt[max(0, dr):height - max(0, -dr), max(0, dc):width - max(0, -dc)]
        dst_sum += src_sum
        dst_cnt += src_cnt
    holes = (~filled) & (neigh_cnt >= 3)
    filled = filled | holes

    valid_count = int(filled.sum())
    if valid_count == 0:
        return None
    out = np.full((height, width), NC_FILL, dtype="float32")
    out[filled] = cell_avg[filled].astype("float32")
    out[holes] = (neigh_sum[holes] / neigh_cnt[holes]).astype("float32")
    return out, transform, valid_count


def _write_grid(path: Path, grid: np.ndarray, transform, band: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path, "w", driver="GTiff", height=grid.shape[0], width=grid.shape[1],
        count=1, dtype="float32", crs="EPSG:4326", transform=transform,
        nodata=NC_FILL, compress="deflate", tiled=True,
    ) as dst:
        dst.write(grid, 1)
        dst.set_band_description(1, band)
    return path


# === Routes ===

@router.get("/search")
def search_s5p(
    north: float = Query(...), south: float = Query(...),
    east: float = Query(...), west: float = Query(...),
    dateFrom: str = Query(...), dateTo: str = Query(...),
    cloudMax: int = Query(100, ge=0, le=100),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=SEARCH_LIMIT),
):
    _validate_bounds(north, south, east, west)
    if not dateFrom or not dateTo or dateFrom > dateTo:
        raise HTTPException(status_code=400, detail="بازه زمانی نامعتبر است")

    cache_key = f"{west:.2f},{south:.2f},{east:.2f},{north:.2f}|{dateFrom}|{dateTo}|{cloudMax}|{limit}"
    with _SEARCH_CACHE_LOCK:
        cached = _SEARCH_CACHE.get(cache_key)
    if cached and time.time() - cached[0] < SEARCH_CACHE_TTL:
        return cached[1]

    body = {
        "collections": [S5P_COLLECTION],
        "bbox": [west, south, east, north],
        "datetime": f"{dateFrom}T00:00:00Z/{dateTo}T23:59:59Z",
        "limit": DISCOVERY_LIMIT,
        # Pass discovery uses ONE product: live passes arrive as many segment
        # items per band, so querying all bands would let a single day eat the
        # item budget of a months-wide search.
        "filter": {"op": "=", "args": [{"property": "s5p:product_name"}, DISCOVERY_PRODUCT]},
        "filter-lang": "cql2-json",
        "sortby": [{"field": "datetime", "direction": "desc"}],
    }
    items = _discovery_items(body, DISCOVERY_LIMIT)
    if not items:
        body.pop("sortby", None)  # older servers may not support sorting
        items = _discovery_items(body, DISCOVERY_LIMIT)
    passes = _group_passes(items)[:limit]

    # Metrics decide "valuable results": passes with no valid data over the
    # AOI are dropped, cloudy passes are filtered by the cloud slider. The
    # whole metric phase is bounded by METRIC_BUDGET; passes left unmeasured
    # are returned unfiltered (fail open) so the search always returns fast.
    def metric(entry):
        try:
            for band in ("no2", "hcho", "so2", "o3", "co", "ch4"):
                candidates = _select_granules(entry, band, (west, south, east, north))
                if candidates:
                    href = (candidates[0].get("assets") or {}).get(band, {}).get("href")
                    if href:
                        return entry, _pass_metrics(href, (west, south, east, north))
        except Exception:
            pass
        return entry, (None, None)

    measured = {}
    pool = ThreadPoolExecutor(max_workers=METRIC_WORKERS)
    futures = [pool.submit(metric, entry) for entry in passes]
    try:
        for future in as_completed(futures, timeout=METRIC_BUDGET):
            entry, (cloud_pct, coverage_pct) = future.result()
            measured[entry["id"]] = (cloud_pct, coverage_pct)
    except Exception:
        pass  # budget expired (or a worker failed): the rest fail open
    finally:
        for future in futures:
            future.cancel()
        pool.shutdown(wait=False, cancel_futures=True)

    rows = []
    for entry in passes:
        cloud_pct, coverage_pct = measured.get(entry["id"], (None, None))
        if coverage_pct is not None and coverage_pct <= 0:
            continue
        if cloud_pct is not None and cloud_pct > cloudMax:
            continue
        rows.append(_pass_scene(entry, (west, south, east, north), cloud_pct, coverage_pct))

    response = {
        "success": True,
        "data": rows,
        "total": len(rows),
        "message": f"{len(rows)} صحنه Sentinel-5P یافت شد" if rows
        else "صحنه Sentinel-5P با داده معتبر در این محدوده یافت نشد",
    }
    with _SEARCH_CACHE_LOCK:
        if len(_SEARCH_CACHE) >= 500:
            _SEARCH_CACHE.clear()
        _SEARCH_CACHE[cache_key] = (time.time(), response)
    return response


@router.get("/download-links")
def download_links(scene_id: str = Query(...)):
    """Download links for one scene: one direct Microsoft URL per raw file
    (labeled with the segment time range when a band arrives as several
    segments) plus one whole-scene GeoTIFF entry per band. Cropping happens
    only in the processing job.
    """
    entry = _resolve_pass(scene_id)

    links = []
    for band in sorted(entry["granules"], key=S5P_BANDS.index):
        label = BAND_LABELS.get(band, band)
        files = []
        for item in _select_granules(entry, band, None):
            href = (item.get("assets") or {}).get(band, {}).get("href")
            if href:
                files.append((item, href))
        if not files:
            continue
        for item, href in files:
            filename = str(href).split("/")[-1].split("?")[0]
            if len(files) > 1:
                # The reliable granule time range is encoded in the file name
                # (..._YYYYMMDDTHHMMSS_YYYYMMDDTHHMMSS_...); the item's
                # start/end properties cover only part of it.
                match = re.search(r"_(\d{8})T(\d{6})_(\d{8})T(\d{6})_", filename)
                if match:
                    start = f"{match.group(2)[:2]}:{match.group(2)[2:4]}"
                    end = f"{match.group(4)[:2]}:{match.group(4)[2:4]}"
                else:
                    props = item.get("properties") or {}
                    start = str(props.get("start_datetime") or "")[11:16]
                    end = str(props.get("end_datetime") or "")[11:16]
                raw_label = f"{label} — NetCDF خام ({start}–{end} UTC)"
            else:
                raw_label = f"{label} — NetCDF خام"
            links.append({
                "band": band,
                "label": raw_label,
                "url": sign_asset_url(href),
                "filename": filename,
            })
        links.append({
            "band": band,
            "label": f"{label} — GeoTIFF ژئومرجع‌شده (کل صحنه)",
            "url": f"/s5p/geotiff?scene_id={scene_id}&band={band}",
            "filename": f"S5P_{band}_{scene_id}.tif",
        })
    if not links:
        raise HTTPException(status_code=404, detail="فایلی برای دانلود یافت نشد")
    return JSONResponse(content={
        "success": True,
        "scene_id": scene_id,
        "links": links,
        "total": len(links),
        "skipped": [],
    })


@router.get("/geotiff")
def download_geotiff(scene_id: str = Query(...), band: str = Query(...)):
    """Georeferenced (EPSG:4326) GeoTIFF of one band of a pass, covering the
    ENTIRE scene. Cropping to an area happens only in the processing job."""
    band = band.lower()
    if band not in S5P_BANDS:
        raise HTTPException(status_code=400, detail="باند Sentinel-5P نامعتبر است")
    entry = _resolve_pass(scene_id)

    granules = _select_granules(entry, band, None)
    if not granules:
        raise HTTPException(status_code=404, detail="فایل این باند یافت نشد")

    west = min(item["bbox"][0] for item in granules if item.get("bbox"))
    south = min(item["bbox"][1] for item in granules if item.get("bbox"))
    east = max(item["bbox"][2] for item in granules if item.get("bbox"))
    north = max(item["bbox"][3] for item in granules if item.get("bbox"))
    bounds = (west, south, east, north)

    entries = [((item.get("assets") or {}).get(band, {}).get("href"), band)
               for item in granules if (item.get("assets") or {}).get(band, {}).get("href")]

    cache_name = (f"s5p_{scene_id}_{band}_full_"
                  + f"_{uuid.uuid4().hex[:6]}.tif")
    out_path = DOWNLOAD_DIR / cache_name

    acquired = _GEO_TIFF_SEMAPHORE.acquire(timeout=90)
    if not acquired:
        raise HTTPException(status_code=503, detail="صف ساخت GeoTIFF شلوغ است؛ لطفاً کمی بعد تلاش کنید")
    try:
        try:
            result = _grid_variable(entries, bounds)
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        if result is None:
            raise HTTPException(
                status_code=404,
                detail="داده معتبری برای این باند در محدوده یافت نشد (پاس ماهواره بدون بازیابی معتبر)",
            )
        grid, transform, _ = result
        _write_grid(out_path, grid, transform, band)
    finally:
        _GEO_TIFF_SEMAPHORE.release()

    return FileResponse(out_path, media_type="image/tiff", filename=f"S5P_{band}.tif")


@router.post("/process")
def enqueue_process(request: ProcessRequest):
    """Grid/merge/crop the selected bands of the selected passes.

    Same request shape and URL layout as /landsat/process.
    """
    if request.dataset.upper() != "S5P":
        raise HTTPException(status_code=400, detail="دیتاست نامعتبر است")
    if request.process_type != "crop":
        raise HTTPException(status_code=400, detail="عملیات پردازشی نامعتبر است")

    bands = [b.strip().lower() for b in request.bands if b.strip()] or list(S5P_BANDS)
    unknown = [b for b in bands if b not in S5P_BANDS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"باند نامعتبر: {', '.join(unknown)}")
    if request.bounds:
        b = request.bounds
        _validate_bounds(b["north"], b["south"], b["east"], b["west"])

    job_id = JOBS.submit(
        {
            "dataset": "S5P",
            "process_type": "crop",
            "scene_ids": request.scene_ids,
            "message": "در صف برش و ادغام قرار گرفت",
        },
        {"scene_ids": request.scene_ids, "bands": bands, "bounds": request.bounds},
    )
    return JSONResponse(status_code=202, content={
        "success": True,
        "job_id": job_id,
        "status": "queued",
        "job_url": f"/s5p/jobs/{job_id}",
    })


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    job = JOBS.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="کار پردازش یافت نشد")
    return job


@router.get("/jobs")
def list_jobs():
    jobs = JOBS.list_jobs()
    return {"jobs": jobs, "total": len(jobs)}


@router.get("/file-download")
def download_job_file(path: str = Query(...)):
    safe_name = Path(path).name
    file_path = DOWNLOAD_DIR / safe_name
    if not file_path.is_file() or file_path.suffix.lower() not in (".zip", ".tif", ".tiff"):
        raise HTTPException(status_code=404, detail="فایل دانلود یافت نشد")
    media = "application/zip" if file_path.suffix.lower() == ".zip" else "image/tiff"
    return FileResponse(file_path, media_type=media, filename=safe_name)


# === Job execution ===

def _run_job(job_id: str, payload: dict) -> None:
    scene_ids = payload["scene_ids"]
    bands = payload["bands"]
    bounds = payload.get("bounds")

    JOBS.update_job(job_id, status="running",
                    started_at=datetime.utcnow().isoformat(), progress=5,
                    message="در حال دریافت اطلاعات صحنه‌ها...")
    try:
        entries = [_resolve_pass(scene_id) for scene_id in scene_ids]

        if bounds:
            crop = (bounds["west"], bounds["south"], bounds["east"], bounds["north"])
        else:
            west = min(e["bbox"][0] for e in entries if e["bbox"])
            south = min(e["bbox"][1] for e in entries if e["bbox"])
            east = max(e["bbox"][2] for e in entries if e["bbox"])
            north = max(e["bbox"][3] for e in entries if e["bbox"])
            crop = (west, south, east, north)

        generated: List[Path] = []
        empty_bands: List[str] = []
        try:
            outputs: List[Tuple[str, Path]] = []
            for index, band in enumerate(bands, start=1):
                JOBS.update_job(job_id, progress=5 + int(85 * (index - 1) / len(bands)),
                                message=f"در حال شبکه‌بندی و ادغام باند {BAND_LABELS.get(band, band)}...")
                granules = []
                for entry in entries:
                    for item in _select_granules(entry, band, crop):
                        href = (item.get("assets") or {}).get(band, {}).get("href")
                        if href:
                            granules.append((href, band))
                if not granules:
                    empty_bands.append(band)
                    continue
                result = _grid_variable(granules, crop)
                if result is None:
                    empty_bands.append(band)
                    continue
                grid, transform, valid = result
                filename = f"S5P_{band}_{uuid.uuid4().hex[:8]}.tif"
                tif_path = _write_grid(DOWNLOAD_DIR / filename, grid, transform, band)
                generated.append(tif_path)
                outputs.append((f"S5P_{band}.tif", tif_path))

            if not outputs:
                raise RuntimeError(
                    "داده معتبری در محدوده انتخابی یافت نشد؛ "
                    "صحنه‌های دیگری را انتخاب کنید یا محدوده را تغییر دهید"
                )

            if len(outputs) == 1:
                download_name = outputs[0][1].name
            else:
                zip_name = f"s5p_{uuid.uuid4().hex[:8]}.zip"
                zip_path = DOWNLOAD_DIR / zip_name
                with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
                    for arcname, tif_path in outputs:
                        archive.write(tif_path, arcname)
                generated.append(zip_path)
                download_name = zip_name

            message = "فایل رستر آماده دانلود است (EPSG:4326)"
            if empty_bands:
                message += " — بدون داده در این محدوده: " + "، ".join(
                    BAND_LABELS.get(b, b) for b in empty_bands)
            JOBS.update_job(job_id, status="success", progress=100,
                            finished_at=datetime.utcnow().isoformat(),
                            download_url=f"/s5p/file-download?path={download_name}",
                            message=message)
        except Exception as error:
            JOBS.update_job(job_id, status="failed",
                            finished_at=datetime.utcnow().isoformat(),
                            error=_humanize_error(error))
        finally:
            for path in generated[:-1]:
                try:
                    if path.exists():
                        path.unlink()
                except OSError:
                    pass
    except Exception as error:
        JOBS.update_job(job_id, status="failed",
                        finished_at=datetime.utcnow().isoformat(),
                        error=_humanize_error(error))
