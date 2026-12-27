"""Shared helpers for Planetary Computer static raster datasets.

Holds the dataset/layer definitions for ESA WorldCover and JRC Global Surface
Water and the COG mosaic/crop engine used by the queued crop jobs.

COG access is streamed over ``/vsicurl/`` from the SAS-signed Planetary Computer
blob URLs, so no dataset is ever mirrored locally. Map previews are rendered by
the Planetary Computer titiler (item ``tilejson`` / ``rendered_preview`` assets),
exactly like Landsat/Sentinel scene previews.
"""

from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np
import rasterio
from rasterio.merge import merge
from rasterio.warp import calculate_default_transform, reproject, Resampling
from rasterio.windows import from_bounds

from landsat import sign_asset_url, stac_request, STAC_BASE_URL

# Safety cap for a single mosaic: 64 megapixels (~64 MB uint8). Larger requests
# are coarsened instead of failing so big AOIs still produce a usable GeoTIFF.
MAX_MOSAIC_PIXELS = 64_000_000

# GDAL options for remote COG reads: skip directory listings and keep curl
# timeouts generous (first byte of a cold tile can be slow).
VSICURL_ENV = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.tiff",
    "GDAL_HTTP_TIMEOUT": "120",
    "GDAL_HTTP_CONNECTTIMEOUT": "30",
    "CPL_VSIL_CURL_CACHE_SIZE": "67108864",
}

# === Dataset definitions ===
# "layers" maps band keys (used by the process tab's band selection and the
# download modal) to their labels and raster nodata handling.

DATASETS = {
    "worldcover": {
        "collection": "esa-worldcover",
        "code": "WORLDCOVER",
        "label": "ESA WorldCover",
        "resolution": "۱۰ متر",
        "years": [2020, 2021],
        "layers": {
            "map": {"label": "پوشش زمین (Land Cover)", "nodata": 0},
        },
    },
    "jrc-gsw": {
        "collection": "jrc-gsw",
        "code": "JRC_GSW",
        "label": "JRC Global Surface Water",
        "resolution": "حدود ۲۵ متر",
        "years": [],  # single epoch (1984-2020), no year selector
        "layers": {
            "occurrence": {"label": "فراوانی آب (Occurrence)", "nodata": 255},
            "recurrence": {"label": "بازگشت آب (Recurrence)", "nodata": 255},
            "seasonality": {"label": "فصلی بودن (Seasonality)", "nodata": 255},
            # stored = change + 100 (0..200); 253/254/255 are special classes
            "change": {"label": "شدت تغییر (Change)", "nodata": 255},
            "extent": {"label": "حداکثر گستره آب (Max Extent)", "nodata": 255},
            "transitions": {"label": "گذارها (Transitions)", "nodata": 255},
        },
    },
}


def dataset_config(dataset: str) -> dict:
    config = DATASETS.get(dataset)
    if not config:
        raise KeyError(dataset)
    return config


def fetch_item(collection: str, item_id: str) -> Optional[dict]:
    """Fetch a single STAC item from the Planetary Computer."""
    url = f"{STAC_BASE_URL}/collections/{collection}/items/{item_id}"
    try:
        response = stac_request("GET", url)
        return response.json()
    except Exception:
        return None


def asset_href(item: dict, asset_key: str) -> Optional[str]:
    asset = (item.get("assets") or {}).get(asset_key)
    return asset.get("href") if asset else None


def open_signed(href: str):
    """Open a signed COG URL for windowed remote reads."""
    signed = sign_asset_url(href)
    return rasterio.Env(**VSICURL_ENV), rasterio.open(f"/vsicurl/{signed}")


def intersect_bounds(a: Tuple[float, float, float, float],
                     b: Tuple[float, float, float, float]) -> Optional[Tuple[float, float, float, float]]:
    """Intersect two (west, south, east, north) boxes; None when disjoint."""
    west = max(a[0], b[0])
    south = max(a[1], b[1])
    east = min(a[2], b[2])
    north = min(a[3], b[3])
    if west >= east or south >= north:
        return None
    return west, south, east, north


def mosaic_items(items: List[dict], asset_key: str,
                 bounds: Tuple[float, float, float, float],
                 nodata: Optional[float] = None) -> dict:
    """Mosaic the given items' assets and crop to ``bounds`` (WGS84).

    Returns ``{"array": ndarray, "transform": Affine, "dtype": str,
    "nodata": value, "crs": crs, "resolution": (res_x, res_y)}``.
    The AOI is coarsened (never enlarged) to stay under MAX_MOSAIC_PIXELS.
    """
    if not items:
        raise ValueError("هیچ کاشی‌ای برای موزاییک موجود نیست")
    west, south, east, north = bounds

    sources = []
    envs = []
    try:
        for item in items:
            href = asset_href(item, asset_key)
            if not href:
                continue
            env, source = open_signed(href)
            env.__enter__()
            envs.append(env)
            sources.append(source)
        if not sources:
            raise ValueError("فایل رستر برای این کاشی‌ها یافت نشد")

        first = sources[0]
        crs = first.crs
        res_x = abs(first.transform.a)
        res_y = abs(first.transform.e)

        # Coarsen if the AOI at native resolution exceeds the safety cap.
        width = max(1, int(round((east - west) / res_x)))
        height = max(1, int(round((north - south) / res_y)))
        pixels = width * height
        if pixels > MAX_MOSAIC_PIXELS:
            scale = (pixels / MAX_MOSAIC_PIXELS) ** 0.5
            res_x *= scale
            res_y *= scale

        # Work in the source CRS: these collections are EPSG:4326, but stay
        # correct if a future asset is not.
        src_bounds = bounds
        if crs and crs.to_epsg() != 4326:
            from rasterio.warp import transform_bounds as _transform_bounds
            src_bounds = _transform_bounds("EPSG:4326", crs, west, south, east, north)

        nodata_value = nodata if nodata is not None else first.nodata
        mosaic, transform = merge(
            sources, bounds=src_bounds, res=(res_x, res_y), nodata=nodata_value,
        )

        if crs and crs.to_epsg() != 4326:
            dst_transform, dst_width, dst_height = calculate_default_transform(
                crs, "EPSG:4326", mosaic.shape[2], mosaic.shape[1], *src_bounds,
            )
            reprojected = np.zeros((dst_height, dst_width), dtype=mosaic.dtype)
            reproject(
                source=mosaic[0], destination=reprojected,
                src_transform=transform, src_crs=crs,
                dst_transform=dst_transform, dst_crs="EPSG:4326",
                resampling=Resampling.nearest,
            )
            window = from_bounds(west, south, east, north, transform=dst_transform) \
                .round_offsets().round_lengths()
            row_start = max(0, int(window.row_off))
            col_start = max(0, int(window.col_off))
            row_stop = min(reprojected.shape[0], row_start + int(window.height))
            col_stop = min(reprojected.shape[1], col_start + int(window.width))
            array = reprojected[row_start:row_stop, col_start:col_stop]
            transform = dst_transform * rasterio.Affine.translation(col_start, row_start)
        else:
            array = mosaic[0]

        return {
            "array": array,
            "transform": transform,
            "dtype": array.dtype,
            "nodata": nodata_value,
            "crs": "EPSG:4326",
            "resolution": (res_x, res_y),
        }
    finally:
        for source in sources:
            try:
                source.close()
            except Exception:
                pass
        for env in envs:
            try:
                env.__exit__(None, None, None)
            except Exception:
                pass


def write_geotiff(path: Path, mosaic: dict, layer_key: str) -> Path:
    """Persist a mosaic dict (from mosaic_items) as a single-band GeoTIFF."""
    path.parent.mkdir(parents=True, exist_ok=True)
    profile = {
        "driver": "GTiff",
        "height": mosaic["array"].shape[0],
        "width": mosaic["array"].shape[1],
        "count": 1,
        "dtype": str(mosaic["dtype"]),
        "crs": mosaic["crs"],
        "transform": mosaic["transform"],
        "nodata": mosaic["nodata"],
        "compress": "deflate",
        "tiled": True,
    }
    with rasterio.open(path, "w", **profile) as destination:
        destination.write(mosaic["array"], 1)
        destination.set_band_description(1, layer_key)
    return path
