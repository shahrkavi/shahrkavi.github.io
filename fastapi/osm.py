"""
Shahrkavi - OpenStreetMap (OSM) router.

Provides:
  GET /osm/tag-values?key=highway  -> available values for a tag key (Taginfo)
  GET /osm/search                  -> matching OSM features in a region (Overpass)
  GET /osm/download                -> matching OSM features as a GeoJSON file
"""

import concurrent.futures
import io
import json
import os
import queue
import tempfile
import threading
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import geopandas as gpd
import pandas as pd
import requests
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel
from shapely.geometry import shape

router = APIRouter()

# Public Overpass mirrors. The first entry is the primary and is queried
# alone first; the rest are queried in parallel as fallbacks.
#
# Verified 2026-12 with queries over Iran:
# - ovp.dresel.systems/api-as serves the Geofabrik ASIA extract (covers
#   Iran): free, no key, ~1s answers, 4 parallel queries per IP and asks for
#   an identifying User-Agent (sent below). Regional siblings (api/ = Europe,
#   api-na/ ...) cover other continents.
# - overpass.nextgis.com: global, free (an API key is requested by their
#   policy but not enforced), no request limits.
# - overpass.private.coffee (formerly overpass.kumi.systems) is the largest
#   free global instance - no rate limit, but periodically overloaded.
# - overpass-api.de usage policy discourages website traffic and it answers
#   us with 502 "server load" pages - kept only as a last resort.
# - overpass.osm.ch is Switzerland-only: it answers "0 elements" for any
#   other country and poisons empty-result handling. Do NOT add it back.
# The whole list can be overridden with the OVERPASS_URLS env var
# (comma-separated) without a redeploy.
OVERPASS_URLS = [u.strip() for u in os.environ.get("OVERPASS_URLS", "").split(",") if u.strip()] or [
    "https://ovp.dresel.systems/api-as/interpreter",
    "https://overpass.nextgis.com/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass-api.de/api/interpreter",
]
# Optional self-hosted project instance, e.g.
# OVERPASS_PROJECT_URL=https://overpass.shahrkavi.ir/api/interpreter
# (empty = not used).
OVERPASS_PROJECT_URL = os.environ.get("OVERPASS_PROJECT_URL", "").strip()
TAGINFO_VALUES_URL = "https://taginfo.openstreetmap.org/api/4/key/values"

OVERPASS_PRIMARY_URL = OVERPASS_URLS[0]

# Successful (non-empty) query results are cached briefly so UI retries and
# repeated exports are instant and spare the public mirrors. Empty results
# are never cached - they may be artifacts of an overloaded mirror.
OVERPASS_CACHE_TTL = 15 * 60
OVERPASS_CACHE_MAX = 8
_overpass_cache: Dict[str, tuple[float, dict]] = {}
_overpass_cache_lock = threading.Lock()

# Runtime budget advertised to the Overpass API inside the query itself.
OVERPASS_TIMEOUT = 180
OVERPASS_CONNECT_TIMEOUT = 10
# HTTP budgets per request - bounded so a slow/offline mirror can't stall the
# whole search for minutes.
OVERPASS_PRIMARY_TIMEOUT = 60
OVERPASS_FALLBACK_TIMEOUT = 45
OVERPASS_USER_AGENT = "Shahrkavi-App/1.0"

# Direct GeoJSON downloads are only offered while the number of matching
# features stays below this limit; larger layers require the processing
# pipeline instead (the UI disables the download link in that case).
OSM_DOWNLOAD_LIMIT = 1000

# Cached tag values: key -> (fetched_at, [(value, count), ...])
_TAG_VALUES_CACHE: Dict[str, tuple[float, List[dict]]] = {}
_TAG_VALUES_TTL = 6 * 3600  # 6 hours

# === Taginfo values ===


@router.get("/tag-values")
def get_tag_values(key: str = Query(..., description="OSM tag key, e.g. highway")):
    """Return the most common values used with a given OSM key."""
    key = key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="کلید نمی‌تواند خالی باشد")

    now = time.time()
    cached = _TAG_VALUES_CACHE.get(key)
    if cached and now - cached[0] < _TAG_VALUES_TTL:
        return {"success": True, "key": key, "values": cached[1]}

    values: List[dict] = []
    try:
        resp = requests.get(
            TAGINFO_VALUES_URL,
            params={"key": key, "filter": "all", "sortname": "count",
                    "sortorder": "desc", "page": 1, "rp": 100},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json().get("data", [])
        values = [
            {"value": item.get("value"), "count": item.get("count", 0)}
            for item in data
            if item.get("value") not in (None, "")
        ][:100]
    except Exception as e:
        print(f"Taginfo lookup failed for '{key}': {e}")

    _TAG_VALUES_CACHE[key] = (now, values)
    return {"success": True, "key": key, "values": values}


# === Overpass query builder ===


def _build_overpass_query(filters: List[dict], bbox: List[float],
                          mode: str, limit: Optional[int] = None,
                          types: Optional[set] = None,
                          selectors: Optional[List[str]] = None) -> str:
    """
    Build an Overpass QL query. Each key/value pair is a separate sub-query
    and the sub-queries are UNION-ed, so multiple pairs are OR-ed together
    (an element is returned if it matches ANY of the pairs).

    bbox is [south, west, north, east]. mode is one of:
      - "count"          -> out count
      - "center"         -> out tags center
      - "geom"           -> out tags center geom
      - "geom_light"     -> out geom (no tags - just geometry for classification)

    types optionally restricts the queried element classes (point / polyline /
    polygon). This matters on large areas: `out ... <limit>` emits nodes before
    ways before relations, so an unrestricted nwr query can spend the whole
    limit on highway=* nodes (crossings, signals) and return zero lines even
    though thousands of ways match.
    """
    south, west, north, east = bbox
    # Overpass selector per geometry class. Closed ways classify as polygons
    # client-side, so polygons fetch ways + relations and filter afterwards
    # (Overpass QL has no "closed ways only" selector).
    selectors_by_type = {
        "point": ("node",),
        "polyline": ("way",),
        "polygon": ("way", "rel"),
    }
    if selectors is None:
        if types:
            selectors = []
            for t in ("point", "polyline", "polygon"):
                if t not in types:
                    continue
                for sel in selectors_by_type.get(t, ()):
                    if sel not in selectors:
                        selectors.append(sel)
            if not selectors:
                selectors = ["nwr"]
        else:
            selectors = ["nwr"]

    sub_queries = []
    for f in filters:
        key = (f.get("key") or "").strip()
        if not key:
            continue
        if f.get("any") or not (f.get("value") or "").strip():
            tag = f'["{key}"]'
        else:
            value = (f.get("value") or "").strip()
            tag = f'["{key}"="{value}"]'
        for sel in selectors:
            sub_queries.append(f"{sel}{tag}({south},{west},{north},{east});")

    if not sub_queries:
        raise ValueError("حداقل یک فیلتر کلید-مقدار الزامی است")

    union_str = "(\n" + "\n".join(sub_queries) + "\n);"

    if mode == "count":
        return f"[out:json][timeout:180];\n{union_str}\nout count;\n"

    if mode == "geom_light":
        out_mode = "geom"
    elif mode == "ids":
        out_mode = "ids"
    else:
        out_mode = "tags center" if mode == "center" else "tags center geom"
    limit_str = f" {limit}" if limit else ""
    return (
        f"[out:json][timeout:180];\n"
        f"{union_str}\n"
        f"out {out_mode}{limit_str};\n"
    )


def _query_overpass(url: str, query: str, read_timeout: float) -> dict:
    """POST one Overpass query to a single endpoint.

    Raises on network errors and non-retryable HTTP errors. Overpass reports
    runtime errors (e.g. query timeout) with a `remark` field even on HTTP 200
    - those are raised as RuntimeError so the caller can fail over.
    """
    resp = requests.post(
        url,
        data=query,
        timeout=(OVERPASS_CONNECT_TIMEOUT, read_timeout),
        headers={
            "Content-Type": "text/plain",
            "Accept": "application/json",
            "User-Agent": OVERPASS_USER_AGENT,
        },
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("remark"):
        raise RuntimeError(f"Overpass runtime error from {url}: {data['remark']}")
    return data


def _is_retryable_overpass_http(exc: requests.exceptions.HTTPError) -> bool:
    """True for rate-limits (429) and gateway errors (5xx); others are fatal."""
    status = exc.response.status_code if exc.response is not None else 0
    return status in (0, 429, 500, 502, 503, 504)


def _overpass_cache_get(query: str) -> Optional[dict]:
    with _overpass_cache_lock:
        entry = _overpass_cache.get(query)
        if entry is None:
            return None
        fetched_at, data = entry
        if time.time() - fetched_at > OVERPASS_CACHE_TTL:
            _overpass_cache.pop(query, None)
            return None
        return data


def _overpass_cache_put(query: str, data: dict) -> None:
    with _overpass_cache_lock:
        _overpass_cache[query] = (time.time(), data)
        while len(_overpass_cache) > OVERPASS_CACHE_MAX:
            _overpass_cache.pop(next(iter(_overpass_cache)), None)


def _overpass_attempt(query: str) -> tuple:
    """One primary + parallel-fallback wave. Returns (data, weak, had_failure).

    data is the first non-empty result (or None), weak is an empty but valid
    result when nothing better was found, had_failure says at least one
    endpoint errored (so a weak/empty result cannot be fully trusted).
    """
    weak_result: Optional[dict] = None
    had_failure = False

    # Primary endpoint first - fast path for the common case.
    try:
        data = _query_overpass(OVERPASS_PRIMARY_URL, query, OVERPASS_PRIMARY_TIMEOUT)
        if data.get("elements"):
            return data, None, False
        weak_result = data
    except requests.exceptions.HTTPError as exc:
        if not _is_retryable_overpass_http(exc):
            raise
        had_failure = True
    except Exception:
        had_failure = True

    # Fallback wave - all remaining endpoints in parallel, first valid wins.
    fallbacks = [url for url in OVERPASS_URLS
                 if url != OVERPASS_PRIMARY_URL]
    if OVERPASS_PROJECT_URL and OVERPASS_PROJECT_URL != OVERPASS_PRIMARY_URL:
        fallbacks.append(OVERPASS_PROJECT_URL)
    if not fallbacks:
        return None, weak_result, had_failure

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=len(fallbacks))
    futures = [
        executor.submit(_query_overpass, url, query, OVERPASS_FALLBACK_TIMEOUT)
        for url in fallbacks
    ]
    try:
        for fut in concurrent.futures.as_completed(futures):
            try:
                data = fut.result()
            except requests.exceptions.HTTPError as exc:
                if not _is_retryable_overpass_http(exc):
                    raise
                had_failure = True
                continue
            except Exception:
                had_failure = True
                continue
            if data.get("elements"):
                return data, None, had_failure
            if weak_result is None:
                weak_result = data
    finally:
        # Don't wait for still-running mirrors once a result is found.
        executor.shutdown(wait=False)

    return None, weak_result, had_failure


def _overpass_post(query: str, use_cache: bool = True) -> dict:
    """POST an Overpass query and return the first valid (non-empty) result.

    The primary public endpoint is queried first with a short budget - most
    queries finish there in a couple of seconds. If it fails (slow, rate
    limited or offline), all remaining endpoints are queried in parallel and
    the first valid result wins, so one slow or broken mirror can no longer
    stall the whole search.

    Overpass mirrors can return HTTP 200 with a `remark` (runtime error) or
    with an empty `elements` list while the query actually has matches. Such
    responses are treated as unreliable: a clean empty from a healthy endpoint
    is trusted, but an empty that coincided with endpoint failures is re-checked
    once (2s later) before it is trusted - that combination usually means
    throttling, not real absence of data.

    Non-empty results are cached briefly (see OVERPASS_CACHE_TTL). One-shot
    bulk queries (chunked job fetches) can pass use_cache=False to keep the
    cache small.
    """
    cached = _overpass_cache_get(query) if use_cache else None
    if cached is not None:
        return cached

    weak_result: Optional[dict] = None
    for attempt in range(2):
        data, weak, had_failure = _overpass_attempt(query)
        if data is not None:
            if use_cache:
                _overpass_cache_put(query, data)
            return data
        if weak is not None and not had_failure:
            return weak
        if weak is not None:
            weak_result = weak
        if attempt == 0:
            time.sleep(2)

    if weak_result is not None:
        return weak_result
    raise RuntimeError(
        "همه سرورهای Overpass در دسترس نیستند؛ چند لحظه بعد دوباره تلاش کنید."
    )


def _parse_filters(filters_json: Optional[str]) -> List[dict]:
    """Parse the frontend filters JSON array into a clean list."""
    if not filters_json:
        return []
    try:
        raw = json.loads(filters_json)
    except (json.JSONDecodeError, TypeError):
        raise HTTPException(status_code=400, detail="فیلترهای جستجو نامعتبر است")
    if not isinstance(raw, list):
        raise HTTPException(status_code=400, detail="فیلترهای جستجو نامعتبر است")

    cleaned = []
    for f in raw:
        if not isinstance(f, dict):
            continue
        key = (f.get("key") or "").strip()
        if not key:
            continue
        cleaned.append({
            "key": key,
            "value": (f.get("value") or "").strip(),
            "any": bool(f.get("any")),
        })
    return cleaned


GEOM_TYPES = ("point", "polyline", "polygon")


def _parse_types(type_param: Optional[str]) -> Optional[set]:
    """Parse the geometry-type filter.

    Accepts a single type or a comma-separated list (e.g. "point,polygon").
    Empty/None means no filtering (all geometry types are exported).
    """
    if not type_param:
        return None
    types = {t.strip().lower() for t in type_param.split(",") if t.strip()}
    if not types or types - set(GEOM_TYPES):
        raise HTTPException(status_code=400, detail="نوع هندسه نامعتبر است")
    return types


def _element_geom_type(elem: dict) -> str:
    """Classify an Overpass element into one of point / polyline / polygon."""
    etype = elem.get("type")
    if etype == "node":
        return "point"
    if etype == "way":
        geometry = elem.get("geometry") or []
        if len(geometry) >= 4:
            first, last = geometry[0], geometry[-1]
            if first.get("lat") == last.get("lat") and first.get("lon") == last.get("lon"):
                return "polygon"
        return "polyline"
    # relations are treated as area features
    return "polygon"


def _element_to_feature(elem: dict) -> dict:
    """Convert an Overpass element (geom mode) to a GeoJSON Feature."""
    etype = elem.get("type")
    eid = elem.get("id")
    tags = elem.get("tags", {})
    geometry = elem.get("geometry")

    geom = None
    if etype == "node" and elem.get("lat") is not None:
        geom = {"type": "Point", "coordinates": [elem["lon"], elem["lat"]]}
    elif geometry:
        coords = [[pt["lon"], pt["lat"]] for pt in geometry]
        if etype == "way" and len(coords) >= 3 and coords[0] == coords[-1]:
            geom = {"type": "Polygon", "coordinates": [coords]}
        else:
            geom = {"type": "LineString", "coordinates": coords}
    elif elem.get("center"):
        center = elem["center"]
        geom = {"type": "Point", "coordinates": [center["lon"], center["lat"]]}

    return {
        "type": "Feature",
        "id": f"{etype}/{eid}",
        "properties": {"id": eid, "type": etype, "tags": tags},
        "geometry": geom,
    }


def _selector_groups(types: Optional[set]) -> List[List[str]]:
    """Element-selector groups to query for the wanted geometry classes.

    One group per query so the output limit is not shared across classes
    (nodes would eat it before any way is emitted). Without a type filter all
    three classes are queried.
    """
    group_types = types or {"point", "polyline", "polygon"}
    groups: List[List[str]] = []
    if "point" in group_types:
        groups.append(["node"])
    line_types = group_types & {"polyline", "polygon"}
    if line_types:
        groups.append(["way"] + (["rel"] if "polygon" in line_types else []))
    return groups


def _run_overpass(filters: List[dict], bbox: List[float],
                  mode: str, limit: Optional[int],
                  types: Optional[set] = None) -> tuple[List[dict], bool]:
    groups = _selector_groups(types)

    elements: List[dict] = []
    for group in groups:
        query = _build_overpass_query(filters, bbox, mode, limit, types, selectors=group)
        data = _overpass_post(query)
        elements.extend(data.get("elements", []))

    if types:
        elements = [el for el in elements if _element_geom_type(el) in types]

    features = [_element_to_feature(el) for el in elements]
    truncated = bool(limit) and len(features) >= limit
    return features, truncated


CHUNK_IDS = 20_000


def _run_overpass_chunked(filters: List[dict], bbox: List[float],
                          types: Optional[set] = None,
                          cap: int = 250_000) -> tuple[List[dict], bool]:
    """Fetch ALL matching elements in batches (queued-job path).

    A single `out ... <limit>` statement can never return more than the limit,
    so this first collects every matching element id (`out ids`, cheap) and
    then fetches the geometry in batches. Returns (features, truncated) where
    truncated means the cap was hit.
    """
    elements: List[dict] = []
    truncated = False

    for group in _selector_groups(types):
        ids_query = _build_overpass_query(filters, bbox, "ids", None, selectors=group)
        ids_data = _overpass_post(ids_query)
        ids_by_type: Dict[str, List[str]] = {}
        for el in ids_data.get("elements", []):
            ids_by_type.setdefault(el.get("type", ""), []).append(str(el.get("id")))

        for etype, id_list in ids_by_type.items():
            for start in range(0, len(id_list), CHUNK_IDS):
                if len(elements) >= cap:
                    truncated = True
                    break
                chunk = id_list[start:start + CHUNK_IDS]
                query = (
                    "[out:json][timeout:300];\n(\n"
                    f"{etype}(id:{','.join(chunk)});\n"
                    ");\nout tags center geom;\n"
                )
                data = _overpass_post(query, use_cache=False)
                elements.extend(data.get("elements", []))
            if truncated:
                break
        if truncated:
            break

    if types:
        elements = [el for el in elements if _element_geom_type(el) in types]

    features = [_element_to_feature(el) for el in elements]
    return features, truncated


def _run_overpass_count(filters: List[dict], bbox: List[float]) -> Optional[int]:
    """Run an Overpass count query and return the total matching elements."""
    try:
        query = _build_overpass_query(filters, bbox, "count", None)
        data = _overpass_post(query)
        total = 0
        for el in data.get("elements", []):
            if el.get("type") == "count":
                try:
                    total += int(el.get("tags", {}).get("total", 0))
                except (TypeError, ValueError):
                    pass
        return total
    except Exception as e:
        print(f"Overpass count query failed: {e}")
        return None


def _bbox_param(north: float, south: float, east: float, west: float) -> List[float]:
    if north <= south or east <= west:
        raise HTTPException(status_code=400, detail="محدوده جغرافیایی نامعتبر است")
    return [south, west, north, east]


# === Endpoints ===


@router.get("/search")
def osm_search(
    north: float = Query(...),
    south: float = Query(...),
    east: float = Query(...),
    west: float = Query(...),
    filters: str = Query(..., description="JSON array of {key, value, any}"),
    limit: int = Query(3000, ge=1, le=10000),
):
    """Search OSM features matching the tag filters inside the region."""
    filters_list = _parse_filters(filters)
    if not filters_list:
        raise HTTPException(status_code=400, detail="حداقل یک فیلتر کلید-مقدار الزامی است")
    bbox = _bbox_param(north, south, east, west)

    try:
        features, data_truncated = _run_overpass(filters_list, bbox, "center", limit)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"خطا در ارتباط با سرور Overpass: {str(e)}")

    # Only ask Overpass for an exact total when the result may be truncated -
    # this avoids a second (slow) Overpass query in the common case.
    if data_truncated:
        total = _run_overpass_count(filters_list, bbox)
    else:
        total = len(features)
    count = total if total is not None else len(features)
    truncated = bool(total is not None and total > limit) or data_truncated

    download_params = (
        f"north={north}&south={south}&east={east}&west={west}"
        f"&filters={filters}"
    )

    return {
        "success": True,
        "type": "osm",
        "count": count,
        "truncated": truncated,
        "features": features,
        "download_url": f"/osm/download?{download_params}",
        "message": f"{count} عنصر یافت شد",
    }


@router.get("/search-layers")
def osm_search_layers(
    request: Request,
    north: float = Query(...),
    south: float = Query(...),
    east: float = Query(...),
    west: float = Query(...),
    filters: str = Query(..., description="JSON array of {key, value, any}"),
    limit: int = Query(10000, ge=1, le=20000),
):
    """Return per-filter OSM layers with counts by geometry type.

    Each key/value pair becomes its own layer (highway_primary, highway_secondary,
    ...). Every layer is queried separately and its elements are classified into
    point (nodes), polyline (open ways) and polygon (closed ways / areas).
    """
    filters_list = _parse_filters(filters)
    if not filters_list:
        raise HTTPException(status_code=400, detail="حداقل یک فیلتر کلید-مقدار الزامی است")
    bbox = _bbox_param(north, south, east, west)

    layers = []
    truncated_any = False
    total = 0
    for f in filters_list:
        name_parts = [f["key"]]
        if f["value"] and not f["any"]:
            name_parts.append(f["value"])
        name = "_".join(name_parts)

        try:
            features, layer_truncated = _run_overpass([f], bbox, "geom_light", limit)
            exact_total = _run_overpass_count([f], bbox)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"خطا در ارتباط با سرور Overpass: {str(e)}")

        counts = {"point": 0, "polyline": 0, "polygon": 0}
        class_of_geom = {"Point": "point", "LineString": "polyline", "Polygon": "polygon"}
        for feat in features:
            key = class_of_geom.get((feat.get("geometry") or {}).get("type"))
            if key:
                counts[key] += 1
        layer_total = exact_total if exact_total is not None else sum(counts.values())
        total += layer_total
        if layer_truncated:
            truncated_any = True

        single_filters = json.dumps([f], ensure_ascii=False)
        base_dl = (
            f"north={north}&south={south}&east={east}&west={west}"
            f"&filters={single_filters}&limit=5000"
        )
        base_url = str(request.base_url)
        layers.append({
            "key": f["key"],
            "value": f["value"],
            "any": f["any"],
            "name": name,
            "total": layer_total,
            "counts": counts,
            "downloadable": layer_total <= OSM_DOWNLOAD_LIMIT,
            "download_url": f"{base_url}osm/download?{base_dl}",
            "download_urls": {
                t: f"{base_url}osm/download?{base_dl}&type={t}" for t in ("point", "polyline", "polygon")
            },
        })

    # Combined download covering every filter at once (not just one layer).
    all_filters = json.dumps(filters_list, ensure_ascii=False)
    combined_dl = (
        f"north={north}&south={south}&east={east}&west={west}"
        f"&filters={all_filters}&limit=5000"
    )
    base_url = str(request.base_url)

    return {
        "success": True,
        "type": "osm",
        "count": total,
        "total": total,
        "truncated": truncated_any,
        "downloadable": total <= OSM_DOWNLOAD_LIMIT,
        "download_url": f"{base_url}osm/download?{combined_dl}",
        "layers": layers,
        "message": f"{total} عنصر یافت شد",
    }


@router.get("/download")
def osm_download(
    north: float = Query(...),
    south: float = Query(...),
    east: float = Query(...),
    west: float = Query(...),
    filters: str = Query(..., description="JSON array of {key, value, any}"),
    limit: int = Query(5000, ge=1, le=20000),
    type: Optional[str] = Query(None, description="Only download features of these geometry types: point, polyline or polygon (comma-separated for several)"),
):
    """Download matching OSM features as a GeoJSON file."""
    filters_list = _parse_filters(filters)
    if not filters_list:
        raise HTTPException(status_code=400, detail="حداقل یک فیلتر کلید-مقدار الزامی است")
    bbox = _bbox_param(north, south, east, west)

    types = _parse_types(type)

    try:
        features, _ = _run_overpass(filters_list, bbox, "geom", limit, types=types)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"خطا در ارتباط با سرور Overpass: {str(e)}")

    fc = {
        "type": "FeatureCollection",
        "name": "shahrkavi_osm",
        "generated": datetime.utcnow().isoformat() + "Z",
        "filters": filters_list,
        "features": features,
    }

    key_parts = [
        f["key"] + (f"={f['value']}" if f["value"] and not f["any"] else "")
        for f in filters_list
    ]
    filename = "_".join(key_parts).replace("/", "_") or "osm"
    if types:
        filename += "_" + "-".join(sorted(types))
    content = json.dumps(fc, ensure_ascii=False, indent=2)

    return Response(
        content=content,
        media_type="application/geo+json",
        headers={
            "Content-Disposition": f'attachment; filename="osm_{filename}.geojson"'
        },
    )


# === Vector export (processing) ===


EXPORT_FORMATS = {
    "shp": ("Shapefile (ZIP)", "application/zip", "zip"),
    "geojson": ("GeoJSON", "application/geo+json", "geojson"),
    "kml": ("KML", "application/vnd.google-earth.kml+xml", "kml"),
    "gpkg": ("GeoPackage", "application/geopackage+sqlite3", "gpkg"),
    "csv": ("CSV", "text/csv", "csv"),
}


def _layer_name(f: dict) -> str:
    """Build the layer name for a filter, e.g. highway_primary."""
    parts = [f["key"]]
    if f["value"] and not f["any"]:
        parts.append(f["value"])
    return "_".join(parts).replace("/", "_")


def _geom_to_shapely(geom: Optional[dict]):
    if not geom:
        return None
    try:
        return shape(geom)
    except Exception:
        return None


def _features_to_gdf(features: List[dict]) -> gpd.GeoDataFrame:
    """Convert Overpass GeoJSON features to a GeoDataFrame (EPSG:4326).

    OSM tags become DataFrame columns; geometry is kept as shapely objects.
    Features without usable geometry are dropped.
    """
    rows = []
    geoms = []
    for f in features:
        props = f.get("properties", {})
        tags = props.get("tags", {}) or {}
        row = {
            "osm_id": props.get("id"),
            "osm_type": props.get("type"),
            "layer": props.get("layer", ""),
        }
        for k, v in tags.items():
            row[k] = v
        rows.append(row)
        geoms.append(_geom_to_shapely(f.get("geometry")))
    gdf = gpd.GeoDataFrame(rows, geometry=geoms, crs="EPSG:4326")
    return gdf[gdf.geometry.notna()]


def _gdf_type_mask(gdf: gpd.GeoDataFrame, gtype: str):
    if gtype == "point":
        return gdf.geometry.geom_type == "Point"
    if gtype == "polyline":
        return gdf.geometry.geom_type == "LineString"
    return gdf.geometry.geom_type.isin(["Polygon", "MultiPolygon"])


def _export_shp(features_by_layer: Dict[str, List[dict]]) -> bytes:
    """Pack one ESRI Shapefile per (layer, geometry type) into a ZIP."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for layer_name, features in features_by_layer.items():
            gdf = _features_to_gdf(features)
            if gdf.empty:
                continue
            for gtype in ("point", "polyline", "polygon"):
                subset = gdf[_gdf_type_mask(gdf, gtype)]
                if subset.empty:
                    continue
                with tempfile.TemporaryDirectory() as tmp:
                    base = os.path.join(tmp, f"{layer_name}_{gtype}")
                    subset.to_file(base + ".shp", driver="ESRI Shapefile")
                    for fn in sorted(os.listdir(tmp)):
                        zf.write(os.path.join(tmp, fn), f"{layer_name}_{gtype}/{fn}")
    return buf.getvalue()


def _export_single_file(gdf: gpd.GeoDataFrame, fmt: str) -> bytes:
    """Write a GeoDataFrame to a single GeoJSON / KML / GeoPackage file."""
    drivers = {
        "geojson": ("GeoJSON", "geojson"),
        "kml": ("KML", "kml"),
        "gpkg": ("GPKG", "gpkg"),
    }
    driver, ext = drivers[fmt]
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, f"osm.{ext}")
        gdf.to_file(path, driver=driver)
        with open(path, "rb") as fh:
            return fh.read()


def _export_csv(gdf: gpd.GeoDataFrame) -> bytes:
    """Flatten tags and geometry (as WKT) into a CSV file."""
    df = pd.DataFrame(gdf.drop(columns=["geometry"]))
    df.insert(0, "geometry", gdf.geometry.apply(lambda g: g.wkt if g is not None else ""))
    return df.to_csv(index=False).encode("utf-8")


@router.get("/export")
def osm_export(
    north: float = Query(...),
    south: float = Query(...),
    east: float = Query(...),
    west: float = Query(...),
    filters: str = Query(..., description="JSON array of {key, value, any}"),
    limit: int = Query(5000, ge=1, le=20000),
    type: Optional[str] = Query(None, description="Only export features of these geometry types: point, polyline or polygon (comma-separated for several)"),
    format: str = Query("geojson", description="Output format: shp, geojson, kml, gpkg or csv"),
):
    """Convert matching OSM features to a vector format for download.

    Shapefile output is a ZIP containing one shapefile per (layer, geometry
    type). Every other format is a single file that combines all requested
    layers - each feature keeps a ``layer`` attribute to tell them apart.
    """
    fmt = format.strip().lower()
    if fmt not in EXPORT_FORMATS:
        raise HTTPException(status_code=400, detail="فرمت خروجی نامعتبر است")
    filters_list = _parse_filters(filters)
    if not filters_list:
        raise HTTPException(status_code=400, detail="حداقل یک فیلتر کلید-مقدار الزامی است")
    bbox = _bbox_param(north, south, east, west)

    types = _parse_types(type)

    features_by_layer: Dict[str, List[dict]] = {}
    for f in filters_list:
        try:
            features, _ = _run_overpass([f], bbox, "geom", limit, types=types)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"خطا در ارتباط با سرور Overpass: {str(e)}")
        for feat in features:
            feat.setdefault("properties", {})["layer"] = _layer_name(f)
        features_by_layer[_layer_name(f)] = features

    all_features = [ft for feats in features_by_layer.values() for ft in feats]
    if not all_features:
        raise HTTPException(status_code=404, detail="هیچ عنصری برای خروجی یافت نشد")

    if fmt == "shp":
        content = _export_shp(features_by_layer)
    elif fmt == "csv":
        content = _export_csv(_features_to_gdf(all_features))
    else:
        content = _export_single_file(_features_to_gdf(all_features), fmt)

    _, media, ext = EXPORT_FORMATS[fmt]
    name_parts = [f["key"] + (f"={f['value']}" if f["value"] and not f["any"] else "")
                  for f in filters_list]
    filename = "_".join(name_parts).replace("/", "_") or "osm"
    if types:
        filename += "_" + "-".join(sorted(types))
    filename = filename[:100]

    return Response(
        content=content,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="osm_{filename}.{ext}"'},
    )


# === Queued exports (large jobs -> the processing page) ===

# Export jobs write their files here; the shared downloads TTL cleanup
# (see landsat.py) expires them automatically.
DOWNLOADS_DIR = Path(os.path.dirname(os.path.abspath(__file__))) / "downloads"

OSM_JOBS: Dict[str, dict] = {}
OSM_JOB_QUEUE: queue.Queue = queue.Queue()
JOB_LIMIT_MAX = 500_000
JOB_DEFAULT_CAP = 250_000


class OsmExportJobRequest(BaseModel):
    north: float
    south: float
    east: float
    west: float
    filters: list
    type: Optional[str] = None
    format: str = "shp"
    limit: Optional[int] = None


def _update_osm_job(job_id: str, **fields) -> None:
    job = OSM_JOBS.get(job_id)
    if job is not None:
        job.update(fields)


def _run_osm_export_job(job_id: str, request: "OsmExportJobRequest") -> None:
    _update_osm_job(
        job_id, status="running", started_at=datetime.utcnow().isoformat(),
        progress=5, message="در حال دریافت داده‌ها از Overpass...",
    )
    try:
        bbox = _bbox_param(request.north, request.south, request.east, request.west)
        filters_list = _parse_filters(json.dumps(request.filters, ensure_ascii=False))
        if not filters_list:
            raise ValueError("حداقل یک فیلتر کلید-مقدار الزامی است")
        types = _parse_types(request.type)
        fmt = request.format.strip().lower()
        if fmt not in EXPORT_FORMATS:
            raise ValueError("فرمت خروجی نامعتبر است")

        truncated_any = False
        features_by_layer: Dict[str, List[dict]] = {}
        for index, f in enumerate(filters_list):
            features, layer_truncated = _run_overpass_chunked(
                [f], bbox, types=types,
                cap=request.limit or JOB_DEFAULT_CAP,
            )
            for feat in features:
                feat.setdefault("properties", {})["layer"] = _layer_name(f)
            features_by_layer[_layer_name(f)] = features
            if layer_truncated:
                truncated_any = True
            progress = 10 + int(55 * (index + 1) / len(filters_list))
            _update_osm_job(
                job_id, progress=progress,
                message=f"در حال دریافت داده‌ها ({index + 1}/{len(filters_list)})...",
            )

        all_features = [ft for feats in features_by_layer.values() for ft in feats]
        if not all_features:
            raise ValueError("هیچ عنصری برای خروجی یافت نشد")

        _update_osm_job(job_id, progress=75, message="در حال تبدیل به فرمت خروجی...")
        if fmt == "shp":
            content = _export_shp(features_by_layer)
        elif fmt == "csv":
            content = _export_csv(_features_to_gdf(all_features))
        else:
            content = _export_single_file(_features_to_gdf(all_features), fmt)

        _, _, ext = EXPORT_FORMATS[fmt]
        filename = f"osm_export_{job_id}.{ext}"
        DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
        (DOWNLOADS_DIR / filename).write_bytes(content)

        _update_osm_job(
            job_id, status="success", progress=100,
            finished_at=datetime.utcnow().isoformat(),
            total=len(all_features),
            file_size=len(content),
            truncated=truncated_any,
            message=(f"فایل خروجی آماده است ({len(all_features)} عنصر)"
                     + (" — توجه: به سقف تعداد عناصر رسیدیم و نتیجه ممکن است ناقص باشد"
                        if truncated_any else "")),
            download_url=f"/osm/job-download/{filename}",
        )
    except Exception as exc:
        _update_osm_job(
            job_id, status="failed", finished_at=datetime.utcnow().isoformat(),
            message=str(exc) or "خطا در ساخت فایل خروجی",
        )


def _osm_job_worker() -> None:
    while True:
        try:
            job_id, request = OSM_JOB_QUEUE.get()
            _run_osm_export_job(job_id, request)
        except Exception as exc:
            print(f"OSM job worker error: {exc}")
        finally:
            OSM_JOB_QUEUE.task_done()


_osm_worker_thread = threading.Thread(
    target=_osm_job_worker, daemon=True, name="osm-export-worker"
)
_osm_worker_thread.start()


@router.post("/export-job")
def osm_export_job(request: OsmExportJobRequest):
    """Queue a large OSM export; the result is prepared in the background."""
    if request.limit is not None and not 1 <= request.limit <= JOB_LIMIT_MAX:
        raise HTTPException(status_code=400, detail=f"حد مجاز بین ۱ تا {JOB_LIMIT_MAX} است")
    if request.format.strip().lower() not in EXPORT_FORMATS:
        raise HTTPException(status_code=400, detail="فرمت خروجی نامعتبر است")
    if not _parse_filters(json.dumps(request.filters, ensure_ascii=False)):
        raise HTTPException(status_code=400, detail="حداقل یک فیلتر کلید-مقدار الزامی است")
    _parse_types(request.type)
    _bbox_param(request.north, request.south, request.east, request.west)

    job_id = uuid.uuid4().hex[:12]
    OSM_JOBS[job_id] = {
        "job_id": job_id,
        "status": "queued",
        "progress": 0,
        "message": "در صف پردازش",
        "dataset": "OSM",
        "process_type": "osm_export",
        "format": request.format.strip().lower(),
        "limit": request.limit,
        "created_at": datetime.utcnow().isoformat(),
    }
    OSM_JOB_QUEUE.put((job_id, request))
    return {
        "success": True,
        "job_id": job_id,
        "status": "queued",
        "message": "درخواست در صف پردازش قرار گرفت",
        "job_url": f"/osm/jobs/{job_id}",
    }


@router.get("/jobs")
def osm_jobs():
    jobs = sorted(OSM_JOBS.values(), key=lambda j: j.get("created_at") or "", reverse=True)
    return {"success": True, "jobs": jobs[:20]}


@router.get("/jobs/{job_id}")
def osm_job(job_id: str):
    job = OSM_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="کار پردازش یافت نشد")
    return job


@router.get("/job-download/{filename}")
def osm_job_download(filename: str):
    safe_name = os.path.basename(filename)
    path = DOWNLOADS_DIR / safe_name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="فایل دانلود یافت نشد")
    return FileResponse(
        path,
        filename=safe_name,
        headers={"Cache-Control": "public, max-age=14400, immutable"},
    )


# === Elevation points export (client-generated GeoJSON -> vector formats) ===


class PointsExportRequest(BaseModel):
    geojson: dict
    format: str = "shp"


def _plain_features_to_gdf(features: List[dict]) -> gpd.GeoDataFrame:
    """Convert generic GeoJSON point features to a GeoDataFrame (EPSG:4326).

    Every property becomes a column; features without usable geometry are
    dropped.
    """
    rows = []
    geoms = []
    for f in features:
        props = f.get("properties", {}) or {}
        rows.append(dict(props))
        geoms.append(_geom_to_shapely(f.get("geometry")))
    gdf = gpd.GeoDataFrame(rows, geometry=geoms, crs="EPSG:4326")
    return gdf[gdf.geometry.notna()]


@router.post("/export-points")
def export_points(req: PointsExportRequest):
    """Convert a client-generated GeoJSON FeatureCollection (e.g. elevation
    sample points) into shp / geojson / kml / gpkg / csv for download."""
    fmt = (req.format or "").strip().lower()
    if fmt not in EXPORT_FORMATS:
        raise HTTPException(status_code=400, detail="فرمت خروجی نامعتبر است")

    gj = req.geojson
    if not isinstance(gj, dict) or gj.get("type") != "FeatureCollection":
        raise HTTPException(status_code=400, detail="ورودی باید یک GeoJSON FeatureCollection باشد")
    features = [f for f in (gj.get("features") or []) if isinstance(f, dict)]
    if not features:
        raise HTTPException(status_code=400, detail="هیچ نقطه‌ای برای تبدیل وجود ندارد")

    gdf = _plain_features_to_gdf(features)
    if gdf.empty:
        raise HTTPException(status_code=400, detail="هندسه معتبری در ورودی یافت نشد")
    # Shapefile column names are limited to 10 characters
    if fmt == "shp":
        gdf.columns = [c[:10] for c in gdf.columns]

    if fmt == "shp":
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            with tempfile.TemporaryDirectory() as tmp:
                base = os.path.join(tmp, "elevation_points")
                gdf.to_file(base + ".shp", driver="ESRI Shapefile")
                for fn in sorted(os.listdir(tmp)):
                    zf.write(os.path.join(tmp, fn), fn)
        content = buf.getvalue()
    elif fmt == "csv":
        content = _export_csv(gdf)
    else:
        content = _export_single_file(gdf, fmt)

    _, media, ext = EXPORT_FORMATS[fmt]
    return Response(
        content=content,
        media_type=media,
        headers={
            "Content-Disposition": 'attachment; filename="elevation_points.' + ext + '"',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )
