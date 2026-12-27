"""Shared helpers for Planetary Computer static raster datasets.

Holds the dataset/layer definitions for ESA WorldCover and JRC Global Surface
Water, the class colormaps used for previews, and the COG mosaic/crop engine
used by both the synchronous preview endpoint and the queued crop/merge jobs.

COG access is streamed over ``/vsicurl/`` from the SAS-signed Planetary Computer
blob URLs, so no dataset is ever mirrored locally.
"""

import struct
import zlib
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

# === Colormaps ===

# ESA WorldCover classification:classes color-hints (11 discrete classes).
WORLDCOVER_COLORMAP = {
    10: (0x00, 0x64, 0x00),   # Tree cover
    20: (0xFF, 0xBB, 0x22),   # Shrubland
    30: (0xFF, 0xFF, 0x4C),   # Grassland
    40: (0xF0, 0x96, 0xFF),   # Cropland
    50: (0xFA, 0x00, 0x00),   # Built-up
    60: (0xB4, 0xB4, 0xB4),   # Bare / sparse vegetation
    70: (0xF0, 0xF0, 0xF0),   # Snow and ice
    80: (0x00, 0x64, 0xC8),   # Permanent water bodies
    90: (0x00, 0x96, 0xA0),   # Herbaceous wetland
    95: (0x00, 0xCF, 0x75),   # Mangroves
    100: (0xFA, 0xE6, 0xA0),  # Moss and lichen
}

WORLDCOVER_CLASS_LABELS = {
    10: "پوشش درختی", 20: "بوته‌زار", 30: "مرتع", 40: "زمین کشاورزی",
    50: "ساخت‌وساز", 60: "زمین بایر", 70: "برف و یخ", 80: "آب دائمی",
    90: "تالاب علفی", 95: "جنگل حرا", 100: "خزه و گلسنگ",
}

# JRC GSW transitions classes (discrete).
JRC_TRANSITIONS_COLORMAP = {
    1: (0x08, 0x51, 0x9C),   # Permanent
    2: (0x31, 0x82, 0xBD),   # New permanent
    3: (0xD7, 0x30, 0x1F),   # Lost permanent
    4: (0x6B, 0xAE, 0xD6),   # Seasonal
    5: (0xF1, 0x69, 0x13),   # New seasonal
    6: (0xFD, 0xAE, 0x6B),   # Lost seasonal
    7: (0x23, 0x8B, 0x45),   # Seasonal to permanent
    8: (0xE7, 0x29, 0x8A),   # Permanent to seasonal
    9: (0x78, 0xC6, 0x79),   # Ephemeral permanent
    10: (0xC2, 0xE6, 0x99),  # Ephemeral seasonal
}

JRC_TRANSITION_LABELS = {
    1: "آب دائمی", 2: "آب دائمی جدید", 3: "از‌دست‌رفتن آب دائمی",
    4: "آب فصلی", 5: "آب فصلی جدید", 6: "از‌دست‌رفتن آب فصلی",
    7: "فصلی به دائمی", 8: "دائمی به فصلی", 9: "آب دائمی گذرا",
    10: "آب فصلی گذرا",
}

JRC_EXTENT_COLORMAP = {
    1: (0x00, 0x64, 0xC8),   # Water
}


def _ramp(stops: List[Tuple[float, Tuple[int, int, int]]]):
    """Build a value->RGB callable from (value, rgb) stops (linear)."""
    values = np.array([s[0] for s in stops], dtype="float64")
    colors = np.array([s[1] for s in stops], dtype="float64")

    def apply(data: np.ndarray) -> np.ndarray:
        out = np.empty(data.shape + (3,), dtype="uint8")
        for channel in range(3):
            out[..., channel] = np.clip(
                np.interp(data, values, colors[:, channel]), 0, 255
            ).astype("uint8")
        return out

    return apply


# Continuous layers: fixed semantic ranges (percent / months / change intensity).
# NOTE: the JRC "change" raster is offset-encoded: stored value = change + 100
# (0..200 with 100 = no change); 253/254/255 are special classes (verified
# against the published COGs), handled via ``mask_values``.
JRC_CONTINUOUS_RAMPS = {
    # occurrence & recurrence: 0-100 %
    "occurrence": (0.0, 100.0, _ramp([(0, (0xF7, 0xFB, 0xFF)), (50, (0x6B, 0xAE, 0xD6)), (100, (0x08, 0x30, 0x6B))])),
    "recurrence": (0.0, 100.0, _ramp([(0, (0xF7, 0xFB, 0xFF)), (50, (0x6B, 0xAE, 0xD6)), (100, (0x08, 0x30, 0x6B))])),
    # seasonality: 0-12 months
    "seasonality": (0.0, 12.0, _ramp([(0, (0xF7, 0xFB, 0xFF)), (6, (0x6B, 0xAE, 0xD6)), (12, (0x08, 0x30, 0x6B))])),
    # change intensity: 0..200 (100 = no change; loss -> gain)
    "change": (0.0, 200.0, _ramp([(0, (0xB1, 0x00, 0x26)), (100, (0xF7, 0xF7, 0xF7)), (200, (0x08, 0x30, 0x6B))])),
}

# === Dataset definitions ===

DATASETS = {
    "worldcover": {
        "collection": "esa-worldcover",
        "code": "WORLDCOVER",
        "label": "ESA WorldCover",
        "resolution": "۱۰ متر",
        "years": [2020, 2021],
        "layers": {
            "map": {"label": "پوشش زمین (Land Cover)", "kind": "classes",
                    "colormap": WORLDCOVER_COLORMAP, "nodata": 0},
        },
    },
    "jrc-gsw": {
        "collection": "jrc-gsw",
        "code": "JRC_GSW",
        "label": "JRC Global Surface Water",
        "resolution": "حدود ۲۵ متر",
        "years": [],  # single epoch (1984-2020), no year selector
        "layers": {
            "occurrence": {"label": "فراوانی آب (Occurrence)", "kind": "continuous", "nodata": 255},
            "recurrence": {"label": "بازگشت آب (Recurrence)", "kind": "continuous", "nodata": 255},
            "seasonality": {"label": "فصلی بودن (Seasonality)", "kind": "continuous", "nodata": 255},
            "change": {"label": "شدت تغییر (Change)", "kind": "continuous", "nodata": 255,
                       "mask_values": [253, 254]},
            "extent": {"label": "حداکثر گستره آب (Max Extent)", "kind": "classes",
                       "colormap": JRC_EXTENT_COLORMAP, "nodata": 255},
            "transitions": {"label": "گذارها (Transitions)", "kind": "classes",
                            "colormap": JRC_TRANSITIONS_COLORMAP, "nodata": 255},
        },
    },
}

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


def colorize(array: np.ndarray, layer_key: str, layer_def: dict,
             nodata) -> np.ndarray:
    """Map a raw band to an RGBA uint8 image using the layer's colormap/ramp.

    Unclassified / nodata pixels get alpha 0 (transparent) so previews overlay
    cleanly on the basemap.
    """
    data = np.asarray(array)
    valid = np.isfinite(data)
    if nodata is not None and not (isinstance(nodata, float) and np.isnan(nodata)):
        valid &= data != nodata
    for masked in layer_def.get("mask_values") or []:
        valid &= data != masked

    if layer_def.get("kind") == "classes":
        rgb = np.zeros(data.shape + (3,), dtype="uint8")
        colormap = layer_def.get("colormap") or {}
        for value, color in colormap.items():
            rgb[data == value] = color
        class_valid = np.zeros(data.shape, dtype=bool)
        for value in colormap:
            class_valid |= data == value
        rgba = np.concatenate([rgb, np.where(class_valid, 255, 0).astype("uint8")[..., None]], axis=-1)
        return rgba

    ramp_spec = JRC_CONTINUOUS_RAMPS.get(layer_key)
    if ramp_spec is None:
        # Fallback: percentile grayscale stretch (GHS-style).
        values = data.astype("float64")
        sample = values[valid & (values != 0)]
        if sample.size:
            low, high = np.percentile(sample, [2, 98])
            if high <= low:
                high = low + 1
        else:
            low, high = 0.0, 1.0
        scaled = np.clip((values - low) * 255 / (high - low), 0, 255).astype("uint8")
        scaled[~valid] = 0
        return np.concatenate([np.stack([scaled] * 3, axis=-1),
                               np.where(valid, 255, 0).astype("uint8")[..., None]], axis=-1)

    low, high, ramp = ramp_spec
    values = np.clip(data.astype("float64"), low, high)
    rgb = ramp(values)
    return np.concatenate([rgb, np.where(valid, 255, 0).astype("uint8")[..., None]], axis=-1)


def encode_rgb_png(pixels: np.ndarray) -> bytes:
    """Encode an (H, W, 3) or (H, W, 4) uint8 array as a PNG."""
    height, width = pixels.shape[:2]
    channels = pixels.shape[2]
    color_type = 2 if channels == 3 else 6
    raw = b"".join(b"\x00" + pixels[row].tobytes() for row in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)

    signature = b"\x89PNG\r\n\x1a\n"
    header = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return signature + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
