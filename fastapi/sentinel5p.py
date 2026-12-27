"""Sentinel-5P Level-2 (NetCDF) granule search and download endpoints.

Swath granules are searched through the Planetary Computer STAC API and shown
on the map by their footprint polygons (the NetCDF assets are not rendered as
imagery). Files are proxy-streamed from the signed Azure blob URLs.
"""

import io
import zipfile
from pathlib import Path
from typing import List, Optional

import requests
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from landsat import fetch_all_stac_items, sign_asset_url, _get_http_session
from pc_common import S5P_MODES, S5P_PRODUCTS

router = APIRouter()
DOWNLOAD_DIR = Path(__file__).resolve().parent / "downloads"

S5P_COLLECTION = "sentinel-5p-l2-netcdf"
SEARCH_LIMIT = 500


class ZipRequest(BaseModel):
    item_ids: List[str]
    product: str


def _validate_bounds(north: float, south: float, east: float, west: float) -> None:
    if north <= south or east <= west:
        raise HTTPException(status_code=400, detail="محدوده جغرافیایی نامعتبر است")


@router.get("/products")
def list_products():
    return {
        "success": True,
        "products": [{"key": key, "label": label} for key, label in S5P_PRODUCTS.items()],
        "modes": [{"key": key, "label": label} for key, label in S5P_MODES.items()],
    }


def _granule_row(item: dict, product: str) -> dict:
    props = item.get("properties", {})
    item_id = item.get("id", "")
    start = props.get("start_datetime") or props.get("datetime")
    end = props.get("end_datetime") or start
    return {
        "id": item_id,
        "dataset": "S5P",
        "product": props.get("s5p:product_name", product),
        "product_type": props.get("s5p:product_type", ""),
        "name": f"Sentinel-5P {str(props.get('s5p:product_name', product)).upper()}",
        "date": (start or "")[:10],
        "start_datetime": start,
        "end_datetime": end,
        "orbit": props.get("sat:absolute_orbit"),
        "mode": props.get("s5p:processing_mode", ""),
        "collection_id": props.get("s5p:collection_identifier", ""),
        "bbox": item.get("bbox") or [],
        "footprint": item.get("geometry") or None,
        "download_url": f"/s5p/download?item_id={item_id}&product={product}",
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
    items, truncated = fetch_all_stac_items(body, limit)

    rows = [_granule_row(item, product) for item in items]
    return {
        "success": True,
        "data": rows,
        "total": len(rows),
        "truncated": truncated,
        "s5p": {
            "product": product,
            "mode": mode,
            "products": S5P_PRODUCTS,
        },
        "message": f"{len(rows)} گرانول Sentinel-5P یافت شد" if rows else "گرانول Sentinel-5P یافت نشد",
    }


def _asset_href(item_id: str, product: str) -> str:
    product = product.lower()
    if product not in S5P_PRODUCTS:
        raise HTTPException(status_code=400, detail="محصول Sentinel-5P نامعتبر است")
    url = f"https://planetarycomputer.microsoft.com/api/stac/v1/collections/{S5P_COLLECTION}/items/{item_id}"
    from landsat import stac_request
    try:
        item = stac_request("GET", url).json()
    except Exception:
        raise HTTPException(status_code=404, detail="گرانول یافت نشد")
    href = (item.get("assets") or {}).get(product, {}).get("href")
    if not href:
        raise HTTPException(status_code=404, detail="فایل NetCDF برای این محصول یافت نشد")
    return href


def _stream_url(url: str, filename: str, media_type: str):
    """Proxy-stream a remote file so browsers never talk to Azure directly."""
    session = _get_http_session()
    try:
        response = session.get(url, stream=True, timeout=(30, 300))
        response.raise_for_status()
    except requests.RequestException as error:
        raise HTTPException(status_code=502, detail=f"دانلود فایل ناموفق بود: {error}")

    def iterator():
        try:
            for chunk in response.iter_content(chunk_size=1 << 20):
                if chunk:
                    yield chunk
        finally:
            response.close()

    return StreamingResponse(
        iterator(),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/download")
def download_granule(item_id: str = Query(...), product: str = Query(...)):
    href = _asset_href(item_id, product)
    filename = f"{item_id}_{product.lower()}.nc"
    return _stream_url(sign_asset_url(href), filename, "application/x-netcdf")


@router.get("/download-links")
def download_links(item_ids: str = Query(...), product: str = Query("all")):
    ids = [value.strip() for value in item_ids.split(",") if value.strip()]
    if not ids:
        raise HTTPException(status_code=400, detail="هیچ گرانولی انتخاب نشده است")
    product = product.lower()
    links = []
    for item_id in ids:
        try:
            href = _asset_href(item_id, product if product != "all" else _product_from_id(item_id))
            links.append({"item_id": item_id, "href": sign_asset_url(href)})
        except HTTPException:
            continue
    return {"success": True, "links": links}


def _product_from_id(item_id: str) -> str:
    """Guess the product key from a granule id like S5P_L2_NO2___..."""
    upper = item_id.upper()
    for key in S5P_PRODUCTS:
        token = key.upper().replace("-", "_").ljust(5, "_")
        if f"_{token}_" in f"_{upper.replace('-', '_')}_" or token.rstrip("_") in upper:
            return key
    return "no2"


@router.post("/download-zip")
def download_zip(request: ZipRequest):
    ids = [value.strip() for value in request.item_ids if value.strip()]
    if not ids:
        raise HTTPException(status_code=400, detail="هیچ گرانولی انتخاب نشده است")
    product = request.product.lower()
    if product != "all" and product not in S5P_PRODUCTS:
        raise HTTPException(status_code=400, detail="محصول Sentinel-5P نامعتبر است")

    session = _get_http_session()
    zip_buffer = io.BytesIO()
    missing: List[str] = []
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for item_id in ids:
            try:
                href = _asset_href(item_id, product if product != "all" else _product_from_id(item_id))
            except HTTPException:
                missing.append(item_id)
                continue
            signed = sign_asset_url(href)
            try:
                response = session.get(signed, stream=True, timeout=(30, 600))
                response.raise_for_status()
            except requests.RequestException:
                missing.append(item_id)
                continue
            with archive.open(f"{item_id}.nc", "w") as member:
                for chunk in response.iter_content(chunk_size=1 << 20):
                    if chunk:
                        member.write(chunk)
            response.close()
    zip_buffer.seek(0)
    headers = {"Content-Disposition": 'attachment; filename="S5P_granules.zip"'}
    if missing:
        headers["X-Missing-Granules"] = ",".join(missing)
    return StreamingResponse(zip_buffer, media_type="application/zip", headers=headers)
