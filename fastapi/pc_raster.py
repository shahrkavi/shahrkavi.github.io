"""Planetary Computer static raster datasets: ESA WorldCover & JRC GSW.

Search is STAC-backed against the Planetary Computer; map previews are served
as synchronous cropped PNGs; crop/merge of GeoTIFFs runs as a queued job
(see ``jobqueue``) and is followed on the processing page.
"""

import io
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel

import jobqueue
from landsat import fetch_all_stac_items, sign_asset_url
from pc_common import (
    DATASETS,
    colorize,
    dataset_config,
    encode_rgb_png,
    fetch_item,
    intersect_bounds,
    mosaic_items,
    write_geotiff,
)

router = APIRouter()
DOWNLOAD_DIR = Path(__file__).resolve().parent / "downloads"

# Start the single crop/merge worker on import.
jobqueue.start_worker(lambda job_id, payload: _run_job(job_id, payload), "pc-raster-worker")

WORLD_COVER_YEARS = DATASETS["worldcover"]["years"]


class ProcessSelection(BaseModel):
    layer: str
    year: Optional[int] = None
    item_ids: List[str]


class PcProcessRequest(BaseModel):
    north: float
    south: float
    east: float
    west: float
    selection: List[ProcessSelection]


def _validate_bounds(north: float, south: float, east: float, west: float) -> None:
    if north <= south or east <= west:
        raise HTTPException(status_code=400, detail="محدوده جغرافیایی نامعتبر است")


def _bbox(north: float, south: float, east: float, west: float) -> List[float]:
    return [west, south, east, north]


def _search_items(config: dict, north: float, south: float, east: float, west: float,
                  year: Optional[int] = None) -> List[dict]:
    body = {
        "collections": [config["collection"]],
        "bbox": _bbox(north, south, east, west),
        "limit": 500,
    }
    if year is not None:
        body["datetime"] = f"{year}-01-01T00:00:00Z/{year}-12-31T23:59:59Z"
    items, _ = fetch_all_stac_items(body, 500)
    return items


def _row(config: dict, dataset: str, item: dict, layer_key: str,
         layer_def: dict, year: Optional[int],
         bounds: Tuple[float, float, float, float]) -> dict:
    item_id = item.get("id", "")
    tile_bbox = item.get("bbox") or []
    display = intersect_bounds(bounds, tuple(tile_bbox)) if len(tile_bbox) == 4 else tuple(bounds)
    if display is None:
        return {}
    label = layer_def.get("label", layer_key)
    year_part = f" | {year}" if year is not None else ""
    return {
        "id": f"{config['code']}_{layer_key}_{year or 'epoch'}_{item_id}",
        "dataset": config["code"],
        "item_id": item_id,
        "layer": layer_key,
        "layer_label": label,
        "year": year,
        "tile": item_id,
        "name": f"{config['label']}{year_part} | {item_id}",
        "resolution": config["resolution"],
        "bbox": list(tile_bbox),
        "display_bounds": {"west": display[0], "south": display[1],
                           "east": display[2], "north": display[3]},
        "preview_url": (
            f"/pc-raster/{dataset}/preview?item_id={item_id}&layer={layer_key}"
            + (f"&year={year}" if year is not None else "")
            + f"&north={display[3]}&south={display[1]}&east={display[2]}&west={display[0]}"
        ),
        "original_url": (
            f"/pc-raster/{dataset}/download-original?item_id={item_id}&layer={layer_key}"
            + (f"&year={year}" if year is not None else "")
        ),
    }


@router.get("/{dataset}/layers")
def get_layers(dataset: str):
    try:
        config = dataset_config(dataset)
    except KeyError:
        raise HTTPException(status_code=404, detail="دیتاست رستری نامعتبر است")
    return {
        "success": True,
        "dataset": config["code"],
        "label": config["label"],
        "resolution": config["resolution"],
        "years": config["years"],
        "layers": [
            {"key": key, "label": layer["label"], "kind": layer["kind"]}
            for key, layer in config["layers"].items()
        ],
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
    bounds = (west, south, east, north)

    if dataset == "worldcover":
        if years:
            try:
                requested_years = sorted({int(v) for v in years.split(",") if v.strip()})
            except ValueError:
                raise HTTPException(status_code=400, detail="سال WorldCover نامعتبر است")
        else:
            requested_years = list(config["years"])
        unknown = [y for y in requested_years if y not in config["years"]]
        if unknown:
            raise HTTPException(status_code=400, detail="سال WorldCover نامعتبر است")
        layer_keys = list(config["layers"])
        pairs = [(key, year) for year in requested_years for key in layer_keys]
    else:
        if layers:
            requested_layers = [v.strip().lower() for v in layers.split(",") if v.strip()]
        else:
            requested_layers = list(config["layers"])
        unknown = [k for k in requested_layers if k not in config["layers"]]
        if unknown:
            raise HTTPException(status_code=400, detail="لایه JRC GSW نامعتبر است")
        pairs = [(key, None) for key in requested_layers]

    rows = []
    seen_items: dict = {}
    for layer_key, year in pairs:
        items = _search_items(config, north, south, east, west, year)
        for item in items:
            cache_key = (item.get("id"), year)
            seen_items[cache_key] = item
            row = _row(config, dataset, item, layer_key, config["layers"][layer_key], year, bounds)
            if row:
                rows.append(row)

    return {
        "success": True,
        "data": rows,
        "total": len(rows),
        "pc_raster": {
            "dataset": config["code"],
            "label": config["label"],
            "resolution": config["resolution"],
            "layers": {key: layer["label"] for key, layer in config["layers"].items()},
            "years": config["years"],
        },
        "message": f"{len(rows)} کاشی رستری یافت شد" if rows else "کاشی رستری در این محدوده یافت نشد",
    }


@router.get("/{dataset}/preview")
def preview_pc_raster(
    dataset: str,
    item_id: str = Query(...),
    layer: str = Query(...),
    north: float = Query(...), south: float = Query(...),
    east: float = Query(...), west: float = Query(...),
):
    """Synchronous cropped, colormapped PNG preview for one tile row."""
    try:
        config = dataset_config(dataset)
    except KeyError:
        raise HTTPException(status_code=404, detail="دیتاست رستری نامعتبر است")
    layer = layer.lower()
    if layer not in config["layers"]:
        raise HTTPException(status_code=400, detail="لایه رستری نامعتبر است")
    _validate_bounds(north, south, east, west)

    item = fetch_item(config["collection"], item_id)
    if not item:
        raise HTTPException(status_code=404, detail="کاشی یافت نشد")
    tile_bbox = item.get("bbox")
    display = intersect_bounds((west, south, east, north), tuple(tile_bbox)) \
        if tile_bbox and len(tile_bbox) == 4 else (west, south, east, north)
    if display is None:
        raise HTTPException(status_code=404, detail="کاشی با محدوده انتخابی همپوشانی ندارد")

    layer_def = config["layers"][layer]
    try:
        mosaic = mosaic_items([item], layer, display, nodata=layer_def.get("nodata"))
        rgb = colorize(mosaic["array"], layer, layer_def, mosaic["nodata"])
    except Exception as error:
        raise HTTPException(status_code=500, detail=f"ساخت پیش‌نمایش ناموفق بود: {error}")

    buffer = io.BytesIO()
    buffer.write(encode_rgb_png(rgb))
    buffer.seek(0)
    return StreamingResponse(buffer, media_type="image/png")


@router.get("/{dataset}/download-original")
def download_original(dataset: str, item_id: str = Query(...), layer: str = Query(...)):
    """Direct stream of a tile's original COG (redirect to the signed URL)."""
    try:
        config = dataset_config(dataset)
    except KeyError:
        raise HTTPException(status_code=404, detail="دیتاست رستری نامعتبر است")
    layer = layer.lower()
    if layer not in config["layers"]:
        raise HTTPException(status_code=400, detail="لایه رستری نامعتبر است")
    item = fetch_item(config["collection"], item_id)
    if not item:
        raise HTTPException(status_code=404, detail="کاشی یافت نشد")
    href = (item.get("assets") or {}).get(layer, {}).get("href")
    if not href:
        raise HTTPException(status_code=404, detail="فایل رستر برای این لایه یافت نشد")
    return RedirectResponse(sign_asset_url(href))


@router.post("/{dataset}/process")
def enqueue_process(dataset: str, request: PcProcessRequest):
    """Enqueue a crop/merge job; follow it on the processing page."""
    try:
        config = dataset_config(dataset)
    except KeyError:
        raise HTTPException(status_code=404, detail="دیتاست رستری نامعتبر است")
    _validate_bounds(request.north, request.south, request.east, request.west)

    selection = []
    for entry in request.selection:
        layer = entry.layer.lower()
        if layer not in config["layers"]:
            raise HTTPException(status_code=400, detail=f"لایه نامعتبر: {entry.layer}")
        if dataset == "worldcover" and entry.year not in config["years"]:
            raise HTTPException(status_code=400, detail="سال WorldCover نامعتبر است")
        if not entry.item_ids:
            raise HTTPException(status_code=400, detail="هیچ کاشی‌ای برای این لایه انتخاب نشده است")
        selection.append({"layer": layer, "year": entry.year, "item_ids": entry.item_ids})
    if not selection:
        raise HTTPException(status_code=400, detail="هیچ لایه‌ای انتخاب نشده است")

    job_id = jobqueue.submit(
        {
            "dataset": config["code"],
            "process_type": "crop_merge",
            "scene_ids": [f"{entry['layer']}_{entry['year'] or 'epoch'}" for entry in selection],
            "message": "در صف برش و ادغام قرار گرفت",
        },
        {"dataset": dataset, "request": request.model_dump()},
    )
    return JSONResponse(
        status_code=202,
        content={
            "success": True,
            "job_id": job_id,
            "status": "queued",
            "job_url": f"/pc-raster/jobs/{job_id}",
        },
    )


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    job = jobqueue.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="کار پردازش یافت نشد")
    return job


@router.get("/jobs")
def list_jobs():
    jobs = jobqueue.list_jobs()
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

def _entry_bounds(items: List[dict], aoi: Tuple[float, float, float, float]) -> Optional[Tuple[float, float, float, float]]:
    """Crop bounds = AOI ∩ union of the selected tiles."""
    west, south, east, north = aoi
    for item in items:
        bbox = item.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        west = max(west, bbox[0])
        south = max(south, bbox[1])
        east = min(east, bbox[2])
        north = min(north, bbox[3])
    if west >= east or south >= north:
        return None
    return west, south, east, north


def _run_job(job_id: str, payload: dict) -> None:
    dataset = payload["dataset"]
    request = payload["request"]
    config = dataset_config(dataset)
    aoi = (request["west"], request["south"], request["east"], request["north"])
    selection = request["selection"]

    generated: List[Path] = []
    try:
        outputs: List[Tuple[str, Path]] = []
        for index, entry in enumerate(selection, start=1):
            layer_key = entry["layer"]
            layer_def = config["layers"][layer_key]
            label = layer_def["label"]
            jobqueue.update_job(
                job_id,
                status="running",
                started_at=datetime.utcnow().isoformat(),
                progress=5 + int(85 * (index - 1) / len(selection)),
                message=f"در حال برش و ادغام لایه {label}...",
            )

            items = [item for item in
                     (fetch_item(config["collection"], item_id) for item_id in entry["item_ids"])
                     if item]
            if not items:
                raise RuntimeError(f"کاشی‌های لایه {label} یافت نشد")

            bounds = _entry_bounds(items, aoi)
            if bounds is None:
                raise RuntimeError(f"لایه {label} با محدوده انتخابی همپوشانی ندارد")

            mosaic = mosaic_items(items, layer_key, bounds, nodata=layer_def.get("nodata"))
            year_part = f"_{entry['year']}" if entry.get("year") is not None else ""
            filename = f"{config['code']}_{layer_key}{year_part}_{uuid.uuid4().hex[:8]}.tif"
            tif_path = write_geotiff(DOWNLOAD_DIR / filename, mosaic, layer_key)
            generated.append(tif_path)
            outputs.append((f"{config['code']}_{layer_key}{year_part}.tif", tif_path))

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

        jobqueue.update_job(
            job_id,
            status="success",
            progress=100,
            finished_at=datetime.utcnow().isoformat(),
            download_url=f"/pc-raster/file-download?path={download_name}",
            message="فایل رستر آماده دانلود است",
        )
    except Exception as error:
        jobqueue.update_job(
            job_id,
            status="failed",
            finished_at=datetime.utcnow().isoformat(),
            error=str(error),
        )
    finally:
        # Intermediate per-layer TIFFs are folded into the ZIP; keep only the
        # final artifact (last generated entry) for download.
        for path in generated[:-1]:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
