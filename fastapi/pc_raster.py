"""Planetary Computer static raster datasets: ESA WorldCover & JRC GSW.

These datasets follow the standard scene flow used by Landsat/Sentinel:
search returns selectable tile "scenes" with footprints (previews come from
the Planetary Computer titiler, like every other scene), the download modal
links the raw COG files on Microsoft's servers, and the process tab
crops/merges the selected bands through the queued job system onto the
processing page.
"""

import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from jobqueue import JobQueue
from landsat import fetch_all_stac_items, sign_asset_url
from pc_common import (
    DATASETS,
    asset_href,
    dataset_config,
    fetch_item,
    mosaic_items,
    write_geotiff,
)

router = APIRouter()
DOWNLOAD_DIR = Path(__file__).resolve().parent / "downloads"

JOBS = JobQueue(lambda job_id, payload: _run_job(job_id, payload), "pc-raster-worker")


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


def _tile_name(item: dict, dataset: str) -> str:
    if dataset == "worldcover":
        return str(item.get("properties", {}).get("esa_worldcover:product_tile", item.get("id", "")))
    return str(item.get("id", "")).split("v")[0].rstrip("_")


def _scene(item: dict, dataset: str, config: dict,
           bounds: Tuple[float, float, float, float],
           bands: List[str]) -> dict:
    """Transform a STAC item into the standard frontend scene shape."""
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

    assets = item.get("assets") or {}
    thumbnail = (assets.get("rendered_preview") or {}).get("href") or ""
    tilejson = (assets.get("tilejson") or {}).get("href") or ""
    total_bytes = sum((asset.get("file:bytes") or 0) for asset in assets.values())
    size_str = f"{total_bytes / (1024 * 1024):.1f} مگابایت" if total_bytes else "نامشخص"

    if dataset == "worldcover":
        try:
            year = int(str(item_id).split("_")[3])
        except (IndexError, ValueError):
            year = None
        date = f"{year or 2020}-06-30"
        full_name = f"ESA WorldCover {year}" if year else "ESA WorldCover"
        row_value = str(year or "—")
    else:
        date = (props.get("datetime") or "2020-07-01")[:10]
        full_name = "JRC Global Surface Water 1984-2020"
        row_value = "—"

    # Coverage of the requested AOI by this tile (bbox approximation).
    west, south, east, north = bounds
    if len(bbox) == 4:
        inter_w, inter_s = max(bbox[0], west), max(bbox[1], south)
        inter_e, inter_n = min(bbox[2], east), min(bbox[3], north)
        inter = max(0.0, inter_e - inter_w) * max(0.0, inter_n - inter_s)
        aoi = (east - west) * (north - south)
        coverage = round(100 * inter / aoi, 1) if aoi else 0
    else:
        coverage = 0

    return {
        "id": item_id,
        "satellite": config["label"],
        "satelliteCode": config["code"],
        "fullName": full_name,
        "resolution": config["resolution"],
        "date": date,
        "cloudCover": 0,
        "cloudCategory": "low",
        "lat": round(lat, 4),
        "lng": round(lng, 4),
        "footprint": footprint,
        "thumbnail": thumbnail,
        "tilejson": tilejson,
        "path": _tile_name(item, dataset),
        "row": row_value,
        "size": size_str,
        "quality": "10.0",
        "coveragePercent": coverage,
        "bands": list(bands),
    }


@router.get("/{dataset}/search")
def search_pc_raster(
    dataset: str,
    north: float = Query(...), south: float = Query(...),
    east: float = Query(...), west: float = Query(...),
    years: str | None = Query(None),
    layers: str | None = Query(None),
):
    try:
        config = dataset_config(dataset)
    except KeyError:
        raise HTTPException(status_code=404, detail="دیتاست رستری نامعتبر است")
    _validate_bounds(north, south, east, west)

    # Parameter validation mirrors the query-tab selectors.
    if dataset == "worldcover" and years:
        try:
            requested = {int(v) for v in years.split(",") if v.strip()}
        except ValueError:
            raise HTTPException(status_code=400, detail="سال WorldCover نامعتبر است")
        if not requested <= set(config["years"]):
            raise HTTPException(status_code=400, detail="سال WorldCover نامعتبر است")
    selected_layers = [v.strip() for v in layers.split(",") if v.strip()] if layers else list(config["layers"])
    unknown = [v for v in selected_layers if v not in config["layers"]]
    if unknown:
        raise HTTPException(status_code=400, detail="لایه JRC GSW نامعتبر است")

    rows: List[dict] = []
    if dataset == "worldcover":
        years_list = sorted({int(v) for v in years.split(",") if v.strip()}) if years else list(config["years"])
        for year in years_list:
            body = {
                "collections": [config["collection"]],
                "bbox": [west, south, east, north],
                "datetime": f"{year}-01-01T00:00:00Z/{year}-12-31T23:59:59Z",
                "limit": 500,
            }
            items, _ = fetch_all_stac_items(body, 500)
            rows.extend(_scene(item, dataset, config, (west, south, east, north), selected_layers)
                        for item in items)
    else:
        body = {
            "collections": [config["collection"]],
            "bbox": [west, south, east, north],
            "limit": 500,
        }
        items, _ = fetch_all_stac_items(body, 500)
        rows.extend(_scene(item, dataset, config, (west, south, east, north), selected_layers)
                    for item in items)

    return {
        "success": True,
        "data": rows,
        "total": len(rows),
        "message": f"{len(rows)} کاشی {config['label']} یافت شد" if rows else "کاشی رستری در این محدوده یافت نشد",
    }


@router.get("/{dataset}/download-links")
def download_links(dataset: str, scene_id: str = Query(...)):
    """Raw, SAS-signed Microsoft URLs for each raster asset of a tile."""
    try:
        config = dataset_config(dataset)
    except KeyError:
        raise HTTPException(status_code=404, detail="دیتاست رستری نامعتبر است")
    item = fetch_item(config["collection"], scene_id)
    if not item:
        raise HTTPException(status_code=404, detail=f"صحنه {scene_id} یافت نشد")

    links = []
    for key, asset in (item.get("assets") or {}).items():
        href = asset.get("href")
        if not href or not str(href).lower().split("?")[0].endswith((".tif", ".tiff")):
            continue
        filename = str(href).split("/")[-1].split("?")[0]
        links.append({
            "band": key,
            "label": (config["layers"].get(key) or {}).get("label", key),
            "url": sign_asset_url(href),
            "filename": filename,
        })
    if not links:
        raise HTTPException(status_code=404, detail="فایل رستری برای دانلود یافت نشد")

    return JSONResponse(content={
        "success": True,
        "scene_id": scene_id,
        "links": links,
        "total": len(links),
        "skipped": [],
    })


@router.post("/process")
def enqueue_process(request: ProcessRequest):
    """Enqueue a crop/merge job for the selected scenes and bands.

    Same request shape and URL layout as /landsat/process (dataset and
    scene_ids in the body). Follow the job on the processing page.
    """
    config = None
    dataset_key = None
    for key, candidate in DATASETS.items():
        if candidate["code"] == request.dataset.upper():
            config, dataset_key = candidate, key
            break
    if config is None:
        raise HTTPException(status_code=404, detail="دیتاست رستری نامعتبر است")
    if request.process_type != "crop":
        raise HTTPException(status_code=400, detail="عملیات پردازشی نامعتبر است")

    bands = [b.lower() for b in request.bands if b.strip()] or list(config["layers"])
    unknown = [b for b in bands if b not in config["layers"]]
    if unknown:
        raise HTTPException(status_code=400, detail=f"باند نامعتبر: {', '.join(unknown)}")
    if request.bounds:
        b = request.bounds
        _validate_bounds(b["north"], b["south"], b["east"], b["west"])

    job_id = JOBS.submit(
        {
            "dataset": config["code"],
            "process_type": "crop",
            "scene_ids": request.scene_ids,
            "message": "در صف برش و ادغام قرار گرفت",
        },
        {"dataset": dataset_key, "scene_ids": request.scene_ids,
         "bands": bands, "bounds": request.bounds},
    )
    return JSONResponse(status_code=202, content={
        "success": True,
        "job_id": job_id,
        "status": "queued",
        "job_url": f"/pc-raster/jobs/{job_id}",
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

def _crop_bounds(items: List[dict], bounds: Optional[Dict[str, float]]) -> Tuple[float, float, float, float]:
    """Crop target: the request bounds, or the union of the selected tiles."""
    if bounds:
        return bounds["west"], bounds["south"], bounds["east"], bounds["north"]
    west = south = float("inf")
    east = north = float("-inf")
    for item in items:
        bbox = item.get("bbox") or []
        if len(bbox) == 4:
            west, south = min(west, bbox[0]), min(south, bbox[1])
            east, north = max(east, bbox[2]), max(north, bbox[3])
    return west, south, east, north


def _run_job(job_id: str, payload: dict) -> None:
    dataset = payload["dataset"]
    config = dataset_config(dataset)
    bands = payload["bands"]
    bounds = payload.get("bounds")

    JOBS.update_job(job_id, status="running",
                    started_at=datetime.utcnow().isoformat(), progress=5,
                    message="در حال دریافت اطلاعات کاشی‌ها...")
    items = [item for item in
             (fetch_item(config["collection"], scene_id) for scene_id in payload["scene_ids"])
             if item]
    if not items:
        raise RuntimeError("هیچ‌کدام از کاشی‌های انتخاب‌شده یافت نشد")

    crop = _crop_bounds(items, bounds)
    generated: List[Path] = []
    try:
        outputs: List[Tuple[str, Path]] = []
        for index, band in enumerate(bands, start=1):
            label = config["layers"][band]["label"]
            JOBS.update_job(job_id, progress=5 + int(85 * (index - 1) / len(bands)),
                            message=f"در حال برش و ادغام باند {label}...")
            mosaic = mosaic_items(items, band, crop,
                                  nodata=config["layers"][band].get("nodata"))
            filename = f"{config['code']}_{band}_{uuid.uuid4().hex[:8]}.tif"
            tif_path = write_geotiff(DOWNLOAD_DIR / filename, mosaic, band)
            generated.append(tif_path)
            outputs.append((f"{config['code']}_{band}.tif", tif_path))

        if len(outputs) == 1:
            download_name = outputs[0][1].name
        else:
            zip_name = f"pcr_{dataset}_{uuid.uuid4().hex[:8]}.zip"
            zip_path = DOWNLOAD_DIR / zip_name
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
                for arcname, tif_path in outputs:
                    archive.write(tif_path, arcname)
            generated.append(zip_path)
            download_name = zip_name

        JOBS.update_job(job_id, status="success", progress=100,
                        finished_at=datetime.utcnow().isoformat(),
                        download_url=f"/pc-raster/file-download?path={download_name}",
                        message="فایل رستر آماده دانلود است")
    except Exception as error:
        JOBS.update_job(job_id, status="failed",
                        finished_at=datetime.utcnow().isoformat(), error=str(error))
    finally:
        # Per-band TIFFs are folded into the ZIP; keep only the final artifact.
        for path in generated[:-1]:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
