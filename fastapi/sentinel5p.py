"""Sentinel-5P Level-2 (NetCDF) granule search, download and crop endpoints.

Follows the standard scene flow used by Landsat/Sentinel: search returns
selectable granule "scenes" with swath footprints, the download modal links
the raw NetCDF files on Microsoft's servers, and the process tab grids,
merges and crops the selected variables (bands) through the queued job system
onto the processing page.
"""

import tempfile
import uuid
import zipfile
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
from landsat import fetch_all_stac_items, sign_asset_url, stac_request, _get_http_session

router = APIRouter()
DOWNLOAD_DIR = Path(__file__).resolve().parent / "downloads"

JOBS = JobQueue(lambda job_id, payload: _run_job(job_id, payload), "s5p-worker")

S5P_COLLECTION = "sentinel-5p-l2-netcdf"
SEARCH_LIMIT = 500

# Sentinel-5P L2 products exposed by the app (the atmospheric trace gases;
# the VIIRS/NPP auxiliary cloud masks are intentionally excluded).
S5P_PRODUCTS = {
    "no2": "دی‌اکسید نیتروژن (NO₂)",
    "so2": "دی‌اکسید گوگرد (SO₂)",
    "o3": "ازن کل (O₃)",
    "o3-tcl": "ازن تروپوسفری (O₃ TCL)",
    "co": "مونوکسید کربن (CO)",
    "hcho": "فرمالدهید (HCHO)",
    "ch4": "متان (CH₄)",
    "cloud": "ابر (Cloud Fraction)",
    "aer-ai": "شاخص اروسول (Aerosol Index)",
}

S5P_MODES = {
    "NRTI": "نزدیک به زمان واقعی (NRTI)",
    "OFFL": "پردازش آفلاین (OFFL)",
    "RPRO": "پردازش مجدد (RPRO)",
}

# "Bands" for the crop process = the main variables of each product's
# PRODUCT group in the NetCDF file (verified against the published files;
# qa_value is the per-pixel quality flag). Variables missing from a granule
# are skipped by the worker and listed in the job message.
S5P_VARIABLES = {
    "no2": ["nitrogendioxide_tropospheric_column", "nitrogendioxide_total_column", "qa_value"],
    "so2": ["sulfurdioxide_total_vertical_column", "qa_value"],
    "o3": ["ozone_total_vertical_column", "qa_value"],
    "o3-tcl": ["ozone_tropospheric_vertical_column", "qa_value"],
    "co": ["carbonmonoxide_total_column", "carbonmonoxide_total_column_precision", "qa_value"],
    "hcho": ["formaldehyde_tropospheric_vertical_column", "qa_value"],
    "ch4": ["methane_mixing_ratio", "qa_value"],
    "cloud": ["cloud_fraction", "cloud_albedo", "cloud_top_pressure", "qa_value"],
    "aer-ai": ["absorbing_aerosol_index", "qa_value"],
}

# netCDF default fill for float32; also used as the output nodata value.
NC_FILL = 9.969209968386869e36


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


def _granule_scene(item: dict, product: str,
                   bounds: Tuple[float, float, float, float]) -> dict:
    props = item.get("properties", {})
    item_id = item.get("id", "")
    bbox = item.get("bbox") or [0, 0, 0, 0]

    lng = (bbox[0] + bbox[2]) / 2 if len(bbox) == 4 else 0
    lat = (bbox[1] + bbox[3]) / 2 if len(bbox) == 4 else 0

    footprint = []
    geom = item.get("geometry") or {}
    coords = geom.get("coordinates") or [[]]
    if coords:
        ring = coords[0][0] if geom.get("type") == "MultiPolygon" else coords[0]
        for coord in ring or []:
            if len(coord) >= 2:
                footprint.append({"lat": coord[1], "lng": coord[0]})

    start = props.get("start_datetime") or props.get("datetime") or ""
    date = (start or "")[:10] or (props.get("datetime") or "")[:10]

    assets = item.get("assets") or {}
    total_bytes = sum((asset.get("file:bytes") or 0) for asset in assets.values())
    size_str = f"{total_bytes / (1024 * 1024):.1f} مگابایت" if total_bytes else "نامشخص"

    west, south, east, north = bounds
    if len(bbox) == 4:
        inter = max(0.0, min(bbox[2], east) - max(bbox[0], west)) * \
            max(0.0, min(bbox[3], north) - max(bbox[1], south))
        aoi = (east - west) * (north - south)
        coverage = round(100 * inter / aoi, 1) if aoi else 0
    else:
        coverage = 0

    return {
        "id": item_id,
        "satellite": "Sentinel-5P L2",
        "satelliteCode": "S5P",
        "fullName": f"Sentinel-5P TROPOMI {str(props.get('s5p:product_name', product)).upper()}",
        "resolution": "حدود ۵.۵ کیلومتر",
        "date": date,
        "cloudCover": 0,
        "cloudCategory": "low",
        "lat": round(lat, 4),
        "lng": round(lng, 4),
        "footprint": footprint,
        "thumbnail": "",
        "tilejson": "",
        "path": str(props.get("sat:absolute_orbit", "")),
        "row": str(props.get("s5p:processing_mode", "")),
        "size": size_str,
        "quality": "10.0",
        "coveragePercent": coverage,
        "bands": list(S5P_VARIABLES.get(product, ["qa_value"])),
    }


@router.get("/search")
def search_s5p(
    north: float = Query(...), south: float = Query(...),
    east: float = Query(...), west: float = Query(...),
    dateFrom: str = Query(...), dateTo: str = Query(...),
    product: str = Query("all"),
    mode: str = Query("all"),
    limit: int = Query(200, ge=1, le=SEARCH_LIMIT),
):
    _validate_bounds(north, south, east, west)

    product = product.lower()
    if product != "all" and product not in S5P_PRODUCTS:
        raise HTTPException(status_code=400, detail="محصول Sentinel-5P نامعتبر است")
    mode = mode.upper()
    if mode != "ALL" and mode not in S5P_MODES:
        raise HTTPException(status_code=400, detail="حالت پردازش Sentinel-5P نامعتبر است")
    if not dateFrom or not dateTo or dateFrom > dateTo:
        raise HTTPException(status_code=400, detail="بازه زمانی نامعتبر است")

    filters = []
    if product != "all":
        filters.append({"op": "=", "args": [{"property": "s5p:product_name"}, product]})
    else:
        filters.append({"op": "in", "args": [{"property": "s5p:product_name"}, list(S5P_PRODUCTS)]})
    if mode != "ALL":
        filters.append({"op": "=", "args": [{"property": "s5p:processing_mode"}, mode]})

    body = {
        "collections": [S5P_COLLECTION],
        "bbox": [west, south, east, north],
        "datetime": f"{dateFrom}T00:00:00Z/{dateTo}T23:59:59Z",
        "limit": limit,
        "filter": {"op": "and", "args": filters} if len(filters) > 1 else filters[0],
        "filter-lang": "cql2-json",
    }
    items, _ = fetch_all_stac_items(body, limit)

    rows = []
    for item in items:
        item_product = str((item.get("properties") or {}).get("s5p:product_name", product)).lower()
        rows.append(_granule_scene(item, item_product, (west, south, east, north)))

    return {
        "success": True,
        "data": rows,
        "total": len(rows),
        "message": f"{len(rows)} گرانول Sentinel-5P یافت شد" if rows else "گرانول Sentinel-5P یافت نشد",
    }


@router.get("/download-links")
def download_links(scene_id: str = Query(...)):
    """Raw, SAS-signed Microsoft URL of the granule's NetCDF file."""
    item = _fetch_item(scene_id)
    product = _product_of(item)
    href = (item.get("assets") or {}).get(product, {}).get("href")
    if not href:
        raise HTTPException(status_code=404, detail="فایل NetCDF برای این محصول یافت نشد")
    filename = str(href).split("/")[-1].split("?")[0]
    return JSONResponse(content={
        "success": True,
        "scene_id": scene_id,
        "links": [{
            "band": product,
            "label": S5P_PRODUCTS.get(product, product),
            "url": sign_asset_url(href),
            "filename": filename,
        }],
        "total": 1,
        "skipped": [],
    })


@router.post("/process")
def enqueue_process(request: ProcessRequest):
    """Enqueue a grid/merge/crop job for the selected granules and variables.

    Same request shape as /landsat/process (scene_ids, process_type, bounds,
    bands). Follow the job on the processing page.
    """
    if request.process_type != "crop":
        raise HTTPException(status_code=400, detail="عملیات پردازشی نامعتبر است")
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
        {"scene_ids": request.scene_ids, "bands": [b.strip() for b in request.bands if b.strip()],
         "bounds": request.bounds},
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


# === Helpers ===

def _fetch_item(scene_id: str) -> dict:
    url = f"https://planetarycomputer.microsoft.com/api/stac/v1/collections/{S5P_COLLECTION}/items/{scene_id}"
    try:
        return stac_request("GET", url).json()
    except Exception:
        raise HTTPException(status_code=404, detail="گرانول یافت نشد")


def _product_of(item: dict) -> str:
    props = item.get("properties") or {}
    product = str(props.get("s5p:product_name", "")).lower()
    if product in S5P_PRODUCTS:
        return product
    for key in (item.get("assets") or {}):
        if key in S5P_PRODUCTS:
            return key
    raise HTTPException(status_code=404, detail="محصول Sentinel-5P یافت نشد")


def _download_nc(href: str, dest: Path) -> Path:
    session = _get_http_session()
    signed = sign_asset_url(href)
    try:
        response = session.get(signed, stream=True, timeout=(30, 600))
        response.raise_for_status()
    except requests.RequestException as error:
        raise RuntimeError(f"دانلود فایل NetCDF ناموفق بود: {error}")
    with open(dest, "wb") as handle:
        for chunk in response.iter_content(chunk_size=1 << 20):
            if chunk:
                handle.write(chunk)
    response.close()
    return dest


def _read_subdataset(nc_path: Path, variable: str) -> Optional[np.ndarray]:
    path = f'netcdf:"{nc_path}"://PRODUCT/{variable}'
    try:
        with rasterio.open(path) as ds:
            return ds.read(1)
    except Exception:
        return None


# === Job execution: grid the swath granules onto an equirectangular grid ===

def _run_job(job_id: str, payload: dict) -> None:
    scene_ids = payload["scene_ids"]
    requested_bands = payload["bands"]
    bounds = payload.get("bounds")

    JOBS.update_job(job_id, status="running",
                    started_at=datetime.utcnow().isoformat(), progress=5,
                    message="در حال دریافت اطلاعات گرانول‌ها...")
    items = [item for item in (_fetch_item(scene_id) for scene_id in scene_ids)
             if item]
    if not items:
        raise RuntimeError("هیچ‌کدام از گرانول‌های انتخاب‌شده یافت نشد")

    # Output grid: the request bounds, or the union of the granule bboxes.
    if bounds:
        west, south, east, north = bounds["west"], bounds["south"], bounds["east"], bounds["north"]
    else:
        west = min((item.get("bbox") or [180])[0] for item in items)
        south = min((item.get("bbox") or [0, 90])[1] for item in items)
        east = max((item.get("bbox") or [-180])[2] for item in items)
        north = max((item.get("bbox") or [0, -90])[3] for item in items)
    res = max(0.01, max(east - west, north - south) / 1000)
    width = max(1, int(round((east - west) / res)))
    height = max(1, int(round((north - south) / res)))
    transform = rasterio.Affine(res, 0.0, west, 0.0, -res, north)

    # Bands default to the variables of the first granule's product.
    product = _product_of(items[0])
    bands = requested_bands or S5P_VARIABLES.get(product, ["qa_value"])

    sums: Dict[str, np.ndarray] = {band: np.zeros((height, width), dtype="float64") for band in bands}
    counts: Dict[str, np.ndarray] = {band: np.zeros((height, width), dtype="uint32") for band in bands}
    missing: List[str] = []

    with tempfile.TemporaryDirectory() as tmpdir:
        for index, item in enumerate(items, start=1):
            JOBS.update_job(job_id, progress=5 + int(85 * (index - 1) / len(items)),
                            message=f"در حال پردازش گرانول {index} از {len(items)}...")
            href = (item.get("assets") or {}).get(_product_of(item), {}).get("href")
            if not href:
                continue
            nc_path = _download_nc(href, Path(tmpdir) / f"{item.get('id', index)}.nc")
            try:
                lat = _read_subdataset(nc_path, "latitude")
                lon = _read_subdataset(nc_path, "longitude")
                if lat is None or lon is None:
                    missing.append(f"{item.get('id', '')}:geolocation")
                    continue
                rows = ((north - lat) / res).astype("int64")
                cols = ((lon - west) / res).astype("int64")
                inside = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width) & \
                    np.isfinite(lat) & np.isfinite(lon)

                for band in bands:
                    data = _read_subdataset(nc_path, band)
                    if data is None:
                        if band not in missing:
                            missing.append(band)
                        continue
                    valid = inside & np.isfinite(data) & (np.abs(data) < 1e30)
                    np.add.at(sums[band], (rows[valid], cols[valid]), data[valid].astype("float64"))
                    np.add.at(counts[band], (rows[valid], cols[valid]), 1)
            finally:
                try:
                    nc_path.unlink()
                except OSError:
                    pass

        JOBS.update_job(job_id, progress=92, message="در حال نوشتن خروجی‌ها...")
        generated: List[Path] = []
        try:
            outputs: List[Tuple[str, Path]] = []
            for band in bands:
                out = np.full((height, width), NC_FILL, dtype="float32")
                has = counts[band] > 0
                if not has.any() and band not in missing:
                    missing.append(f"{band}:بدون داده")
                out[has] = (sums[band][has] / counts[band][has]).astype("float32")
                filename = f"S5P_{band}_{uuid.uuid4().hex[:8]}.tif"
                tif_path = DOWNLOAD_DIR / filename
                tif_path.parent.mkdir(parents=True, exist_ok=True)
                with rasterio.open(
                    tif_path, "w", driver="GTiff", height=height, width=width,
                    count=1, dtype="float32", crs="EPSG:4326", transform=transform,
                    nodata=NC_FILL, compress="deflate", tiled=True,
                ) as dst:
                    dst.write(out, 1)
                    dst.set_band_description(1, band)
                generated.append(tif_path)
                outputs.append((f"S5P_{band}.tif", tif_path))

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

            message = "فایل رستر آماده دانلود است"
            if missing:
                message += f" (بدون داده: {', '.join(sorted(set(missing)))})"
            JOBS.update_job(job_id, status="success", progress=100,
                            finished_at=datetime.utcnow().isoformat(),
                            download_url=f"/s5p/file-download?path={download_name}",
                            message=message)
        except Exception as error:
            JOBS.update_job(job_id, status="failed",
                            finished_at=datetime.utcnow().isoformat(), error=str(error))
        finally:
            for path in generated[:-1]:
                try:
                    if path.exists():
                        path.unlink()
                except OSError:
                    pass
