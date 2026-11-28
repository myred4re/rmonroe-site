#!/usr/bin/env python3
"""Download photos from Rob's public iCloud shared album, process them, and
update the Baci site + /workspace/baci-photos archive.

Supports both current CloudKit links (photos.icloud.com/shared/album/TOKEN)
and legacy Shared Streams links (www.icloud.com/sharedalbum/#TOKEN).

No Apple ID or credentials are used. This only works when the album is
anonymously viewable — on iOS 27, Sharing Options set to "Anyone with the
Link"; on iOS 26 or earlier, Shared Album Details → Public Website.

Usage:
  python3 scripts/sync_album.py
  python3 scripts/sync_album.py --album-url URL
  python3 scripts/sync_album.py --fail-if-empty
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    from PIL import Image, ImageOps, ExifTags
except ImportError:
    print("Pillow is required: pip install pillow pillow-heif", file=sys.stderr)
    sys.exit(1)

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except Exception:
    pillow_heif = None  # HEIC conversion will fail later if needed

TZ = ZoneInfo("America/New_York")
DEFAULT_ALBUM_URL = "https://photos.icloud.com/shared/album/082IqfdWNj18je9gAGCabp4Uw"
CK_HOST = "https://ckdatabasews.icloud.com"
CK_CONTAINER = "com.apple.photos.cloud"
CK_BUILD = "2642Build18"
CK_PARAMS = f"remapEnums=true&getCurrentSyncToken=true&clientBuildNumber={CK_BUILD}&clientMasteringNumber={CK_BUILD}"
CK_RECORD_TYPE = "CPLAssetAndMasterByAssetDateWithoutHiddenOrDeleted"
CK_PAGE_SIZE = 200
CK_MAX_PAGES = 50
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)
WEB_LONG_EDGE = 1600
THUMB_LONG_EDGE = 480
FULL_MAX_LONG_EDGE = 4000  # cap only absurdly large originals
JPEG_FULL_QUALITY = 92
JPEG_WEB_QUALITY = 88
JPEG_THUMB_QUALITY = 82

SEASONS = {
    12: "winter",
    1: "winter",
    2: "winter",
    3: "spring",
    4: "spring",
    5: "spring",
    6: "summer",
    7: "summer",
    8: "summer",
    9: "fall",
    10: "fall",
    11: "fall",
}


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_paths() -> dict[str, Path]:
    root = repo_root()
    # Archive lives next to the site when both are under /workspace;
    # fall back to a folder beside the repo otherwise.
    workspace = root.parent
    archive = workspace / "baci-photos"
    return {
        "archive": archive,
        "site": root,
        "site_web": root / "images" / "web",
        "site_thumbs": root / "images" / "thumbs",
        "site_data": root / "data" / "photos.json",
        "manifest": archive / "manifest.json",
    }


def post_json(url: str, body: dict | list | None, timeout: int = 30) -> tuple[int, Any]:
    data = json.dumps(body if body is not None else {}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "text/plain;charset=UTF-8",
            "Accept": "application/json, text/plain, */*",
            "User-Agent": UA,
            "Origin": "https://photos.icloud.com",
            "Referer": "https://photos.icloud.com/",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            code = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read()
        code = e.code
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, {"error": str(e)}
    text = raw.decode("utf-8", errors="replace") if raw else ""
    try:
        parsed = json.loads(text) if text else None
    except json.JSONDecodeError:
        parsed = text
    return code, parsed


def get_bytes(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def cloudkit_token(url: str) -> str | None:
    m = re.search(r"shared/album/([^/?#]+)", url, re.I)
    if m:
        return m.group(1).strip() or None
    # legacy fragment token
    if "#" in url:
        frag = url.split("#", 1)[1]
        frag = frag.split("?", 1)[0].strip("/")
        return frag or None
    return None


def resolve_cloudkit(token: str) -> dict[str, Any]:
    """Return {ok, status, reason, zone, auth_token, partition, title, raw}."""
    url = (
        f"{CK_HOST}/database/1/{CK_CONTAINER}/production/public/records/resolve"
        f"?{CK_PARAMS}&sharing_url_key={urllib.parse.quote(token)}"
    )
    code, body = post_json(url, {"shortGUIDs": [{"value": token}]})
    result: dict[str, Any] = {"ok": False, "http": code, "raw": body}
    if not isinstance(body, dict):
        result["reason"] = f"Unexpected resolve response (HTTP {code})"
        return result
    row = (body.get("results") or [None])[0]
    if not isinstance(row, dict):
        result["reason"] = body.get("reason") or body.get("serverErrorCode") or f"HTTP {code}"
        return result
    if row.get("serverErrorCode") or not row.get("zoneID"):
        result["reason"] = (
            row.get("reason")
            or row.get("serverErrorCode")
            or "Record not found"
        )
        return result
    zone = row["zoneID"]
    access = row.get("anonymousPublicAccess") or {}
    auth = access.get("token") or ""
    partition = (access.get("databasePartition") or CK_HOST).rstrip("/").removesuffix(":443")
    title = None
    share = row.get("share") or {}
    fields = share.get("fields") or {}
    title_field = fields.get("cloudkit.title") or {}
    if isinstance(title_field, dict):
        title = title_field.get("value") or None
    if not auth:
        result["reason"] = "Resolve succeeded but no anonymous access token was returned"
        return result
    result.update(
        {
            "ok": True,
            "zone": zone,
            "auth_token": auth,
            "partition": partition,
            "title": title,
        }
    )
    return result


def query_cloudkit_pages(resolved: dict[str, Any]) -> tuple[list[dict], list[dict]]:
    """Return (image_masters, video_masters) as CloudKit field dicts plus record metadata."""
    zone = resolved["zone"]
    zone_json = {
        "zoneName": zone.get("zoneName"),
        "ownerRecordName": zone.get("ownerRecordName") or "",
        "zoneType": zone.get("zoneType") or "REGULAR_CUSTOM_ZONE",
    }
    query_url = (
        f"{resolved['partition']}/database/1/{CK_CONTAINER}/production/shared/records/query"
        f"?{CK_PARAMS}&publicAccessAuthToken={urllib.parse.quote(resolved['auth_token'])}"
    )
    images: list[dict] = []
    videos: list[dict] = []
    marker = None
    pages = 0
    while pages < CK_MAX_PAGES:
        body: dict[str, Any] = {
            "query": {
                "recordType": CK_RECORD_TYPE,
                "filterBy": [
                    {
                        "fieldName": "direction",
                        "comparator": "EQUALS",
                        "fieldValue": {"value": "DESCENDING", "type": "STRING"},
                    }
                ],
            },
            "zoneID": zone_json,
            "resultsLimit": CK_PAGE_SIZE,
        }
        if marker:
            body["continuationMarker"] = marker
        code, resp = post_json(query_url, body, timeout=60)
        if code != 200 or not isinstance(resp, dict):
            raise RuntimeError(f"records/query failed (HTTP {code}): {resp}")
        records = resp.get("records") or []
        for rec in records:
            if rec.get("recordType") != "CPLMaster":
                continue
            fields = rec.get("fields") or {}
            item = {
                "recordName": rec.get("recordName"),
                "fields": fields,
                "created": rec.get("created"),
            }
            if is_video_fields(fields):
                videos.append(item)
            else:
                images.append(item)
        marker = resp.get("continuationMarker") or None
        pages += 1
        if not marker:
            break
    return images, videos


def is_video_fields(fields: dict) -> bool:
    item_type = ((fields.get("itemType") or {}).get("value") or "").lower()
    if "movie" in item_type or "video" in item_type:
        return True
    # If the only derivatives are video tracks, treat as video.
    has_image = False
    has_video = False
    for k in fields:
        if not k.startswith("res") or not k.endswith("Res"):
            continue
        if "Vid" in k:
            has_video = True
        else:
            has_image = True
    return has_video and not has_image


def pick_highest_res(fields: dict) -> dict[str, Any] | None:
    """Pick the largest still-image derivative (skip video tracks)."""
    best = None
    best_pixels = -1
    for k, wrapped in fields.items():
        if not k.startswith("res") or not k.endswith("Res") or "Vid" in k:
            continue
        value = (wrapped or {}).get("value") if isinstance(wrapped, dict) else None
        if not isinstance(value, dict):
            continue
        url = value.get("downloadURL") or ""
        if not url or url == "null":
            continue
        width = (fields.get(k[: -len("Res")] + "Width") or {}).get("value") or 0
        height = (fields.get(k[: -len("Res")] + "Height") or {}).get("value") or 0
        try:
            width, height = int(width), int(height)
        except (TypeError, ValueError):
            width, height = 0, 0
        pixels = width * height
        size = value.get("size") or (fields.get(k[: -len("Res")] + "FileSize") or {}).get("value") or 0
        try:
            size = int(size)
        except (TypeError, ValueError):
            size = 0
        # Prefer more pixels; fall back to file size if dimensions are missing.
        score = pixels if pixels > 0 else size
        if score > best_pixels:
            best_pixels = score
            best = {
                "url": url,
                "width": width,
                "height": height,
                "key": k,
                "file_type": value.get("fileType")
                or (fields.get(k[: -len("Res")] + "FileType") or {}).get("value"),
            }
    return best


def field_value(fields: dict, *names: str) -> Any:
    for name in names:
        wrapped = fields.get(name)
        if isinstance(wrapped, dict) and "value" in wrapped:
            return wrapped["value"]
        if wrapped not in (None, {}):
            return wrapped
    return None


def parse_album_date(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        # CloudKit timestamps are often milliseconds or a {timestamp, tz} dict
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OSError, ValueError):
            return None
    if isinstance(value, dict):
        if "timestamp" in value:
            return parse_album_date(value["timestamp"])
        if "value" in value:
            return parse_album_date(value["value"])
    if isinstance(value, str):
        text = value.strip()
        for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text[:19].replace("Z", ""), fmt)
                return dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def exif_datetime(im: Image.Image) -> datetime | None:
    try:
        exif = im.getexif()
    except Exception:
        return None
    if not exif:
        return None
    # 36867 DateTimeOriginal, 36868 DateTimeDigitized, 306 DateTime
    tag_ids = []
    name_to_id = {v: k for k, v in ExifTags.TAGS.items()}
    for name in ("DateTimeOriginal", "DateTimeDigitized", "DateTime"):
        if name in name_to_id:
            tag_ids.append(name_to_id[name])
    # Also check EXIF IFD
    values = []
    for tid in tag_ids:
        if tid in exif and exif[tid]:
            values.append(exif[tid])
    try:
        ifd = exif.get_ifd(ExifTags.IFD.Exif) if hasattr(ExifTags, "IFD") else {}
        for tid in tag_ids:
            if ifd and tid in ifd and ifd[tid]:
                values.append(ifd[tid])
    except Exception:
        pass
    for raw in values:
        text = str(raw).strip()
        for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M:%S%z"):
            try:
                return datetime.strptime(text[:19], fmt[: len("%Y:%m:%d %H:%M:%S")]).replace(
                    tzinfo=None
                )
            except ValueError:
                continue
    return None


def season_for(dt: datetime | None) -> tuple[str | None, int | None, str | None]:
    if not dt:
        return None, None, None
    month = dt.month
    return dt.strftime("%Y-%m-%d"), month, SEASONS[month]


def resize_long_edge(im: Image.Image, long_edge: int) -> Image.Image:
    w, h = im.size
    current = max(w, h)
    if current <= long_edge:
        return im
    scale = long_edge / current
    new_size = (max(1, round(w * scale)), max(1, round(h * scale)))
    return im.resize(new_size, Image.Resampling.LANCZOS)


def save_clean_jpeg(im: Image.Image, path: Path, quality: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rgb = im
    if rgb.mode == "RGBA":
        background = Image.new("RGB", rgb.size, (247, 241, 232))
        background.paste(rgb, mask=rgb.split()[-1])
        rgb = background
    elif rgb.mode != "RGB":
        rgb = rgb.convert("RGB")
    # No EXIF, no ICC with GPS-adjacent data — strip everything.
    rgb.save(path, "JPEG", quality=quality, optimize=True, progressive=True)


def process_image_bytes(
    data: bytes,
    dest_stem: str,
    paths: dict[str, Path],
    guid: str | None,
    original_filename: str | None,
    album_created: datetime | None,
    write_outputs: bool = True,
) -> dict[str, Any]:
    bio = io.BytesIO(data)
    im = Image.open(bio)
    im.load()
    capture = exif_datetime(im)
    source = "exif_DateTimeOriginal" if capture else None
    if capture is None and album_created is not None:
        capture = album_created.replace(tzinfo=None) if album_created.tzinfo else album_created
        source = "album_dateCreated"
    capture_date, month, season = season_for(capture)

    full_name = f"{dest_stem}.jpg"
    full_path = paths["archive"] / "full" / full_name
    web_path = paths["archive"] / "web" / full_name
    thumb_path = paths["archive"] / "thumbs" / full_name

    width = height = None
    if write_outputs:
        # Auto-rotate, then drop metadata by copying pixels into a new image.
        im = ImageOps.exif_transpose(im) or im
        if im.mode not in ("RGB", "L", "RGBA"):
            im = im.convert("RGB")
        full_im = resize_long_edge(im, FULL_MAX_LONG_EDGE)
        web_im = resize_long_edge(im, WEB_LONG_EDGE)
        thumb_im = resize_long_edge(im, THUMB_LONG_EDGE)
        save_clean_jpeg(full_im, full_path, JPEG_FULL_QUALITY)
        save_clean_jpeg(web_im, web_path, JPEG_WEB_QUALITY)
        save_clean_jpeg(thumb_im, thumb_path, JPEG_THUMB_QUALITY)
        # Mirror web + thumbs into the site so it can be deployed on its own.
        save_clean_jpeg(web_im, paths["site_web"] / full_name, JPEG_WEB_QUALITY)
        save_clean_jpeg(thumb_im, paths["site_thumbs"] / full_name, JPEG_THUMB_QUALITY)
        width, height = full_im.size
    else:
        if full_path.is_file():
            with Image.open(full_path) as existing:
                width, height = existing.size
        else:
            im = ImageOps.exif_transpose(im) or im
            width, height = resize_long_edge(im, FULL_MAX_LONG_EDGE).size

    return {
        "id": dest_stem,
        "path": f"full/{full_name}",
        "web_path": f"web/{full_name}",
        "thumb_path": f"thumbs/{full_name}",
        "site_web": f"images/web/{full_name}",
        "site_thumb": f"images/thumbs/{full_name}",
        "original_filename": original_filename,
        "guid": guid,
        "capture_date": capture_date,
        "capture_date_source": source,
        "month": month,
        "season": season,
        "width": width,
        "height": height,
    }


def find_raw_path(paths: dict[str, Path], dest_stem: str) -> Path | None:
    raw_dir = paths["archive"] / "raw"
    if not raw_dir.exists():
        return None
    for ext in (".heic", ".heif", ".jpg", ".jpeg", ".png", ".bin"):
        candidate = raw_dir / f"{dest_stem}{ext}"
        if candidate.is_file() and candidate.stat().st_size > 1000:
            return candidate
    matches = sorted(
        p for p in raw_dir.glob(f"{dest_stem}.*") if p.is_file() and p.stat().st_size > 1000
    )
    return matches[0] if matches else None


def processed_complete(paths: dict[str, Path], dest_stem: str) -> bool:
    name = f"{dest_stem}.jpg"
    needed = [
        paths["archive"] / "full" / name,
        paths["archive"] / "web" / name,
        paths["archive"] / "thumbs" / name,
        paths["site_web"] / name,
        paths["site_thumbs"] / name,
    ]
    return all(p.is_file() and p.stat().st_size > 0 for p in needed)


def infer_raw_ext(data: bytes, file_type: str | None) -> str:
    ftype = (file_type or "").lower()
    if "heic" in ftype or "heif" in ftype:
        return "heic"
    if "jpeg" in ftype or "jpg" in ftype:
        return "jpg"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[4:8] == b"ftyp":
        return "heic"
    return "bin"


def persist_progress(
    paths: dict[str, Path],
    manifest: dict[str, Any],
    photos_out: list[dict],
    videos_out: list[dict],
    failures: list[dict],
    status: str,
) -> None:
    manifest["photos"] = photos_out
    manifest["videos"] = videos_out
    manifest["failures"] = failures
    manifest["season_counts"] = season_counts(photos_out)
    manifest["status"] = status
    manifest["synced_at"] = datetime.now(TZ).isoformat(timespec="seconds")
    write_json(paths["manifest"], manifest)


def load_asset_bytes(
    paths: dict[str, Path],
    dest_stem: str,
    url: str,
    file_type: str | None,
    resume: bool,
) -> bytes:
    if resume:
        existing = find_raw_path(paths, dest_stem)
        if existing:
            print(f"  ↷ {dest_stem} (cached {existing.name})")
            return existing.read_bytes()
    print(f"  ↓ {dest_stem}")
    data = get_bytes(url)
    raw_path = paths["archive"] / "raw" / f"{dest_stem}.{infer_raw_ext(data, file_type)}"
    raw_path.write_bytes(data)
    return data


def filename_from_fields(fields: dict) -> str | None:
    enc = field_value(fields, "filenameEnc", "filename")
    if isinstance(enc, str) and enc and not enc.startswith("{"):
        # Sometimes already decoded
        if enc.isascii() and any(c in enc for c in "./_"):
            return enc
        import base64

        try:
            decoded = base64.b64decode(enc).decode("utf-8", errors="replace")
            if decoded and decoded.isprintable():
                return decoded
        except Exception:
            pass
    return None


def fetch_legacy_sharedstreams(token: str) -> dict[str, Any]:
    """Try the classic Shared Streams API. Returns {ok, photos, host, title, reason}."""
    # Partition guess from first character, then follow 330 redirects.
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    n = alphabet.find(token[0]) if token else -1
    part = (n + 1) if n >= 0 else 1
    host = f"p{part}-sharedstreams.icloud.com"
    for _ in range(4):
        url = f"https://{host}/{token}/sharedstreams/webstream"
        code, body = post_json(url, {"streamCtag": None})
        if isinstance(body, dict) and body.get("X-Apple-MMe-Host"):
            host = body["X-Apple-MMe-Host"]
            continue
        # Some servers put the host only in a header; we can't see it here
        # unless it's in the JSON body. HTTP 330 is unusual for urllib.
        if code in (200,) and isinstance(body, dict) and body.get("photos"):
            return {
                "ok": True,
                "photos": body.get("photos") or [],
                "host": host,
                "title": body.get("streamName"),
                "raw": body,
            }
        return {
            "ok": False,
            "reason": f"sharedstreams HTTP {code}",
            "raw": body,
            "host": host,
        }
    return {"ok": False, "reason": "sharedstreams redirect loop", "host": host}


def fetch_legacy_assets(host: str, token: str, photo_guids: list[str]) -> dict:
    assets: dict = {}
    url = f"https://{host}/{token}/sharedstreams/webasseturls"
    for i in range(0, len(photo_guids), 25):
        batch = photo_guids[i : i + 25]
        code, body = post_json(url, {"photoGuids": batch})
        if code != 200 or not isinstance(body, dict):
            raise RuntimeError(f"webasseturls failed (HTTP {code})")
        items = body.get("items") or {}
        locations = body.get("locations") or {}
        # Merge location hosts onto items
        for guid, item in items.items():
            url_path = item.get("url_path") or item.get("urlPath")
            loc = item.get("url_location") or item.get("urlLocation")
            loc_info = locations.get(loc) or {}
            scheme = (loc_info.get("scheme") or "https")
            host_name = loc_info.get("hostname") or loc
            assets[guid] = item
            if url_path and host_name:
                item["_download"] = f"{scheme}://{host_name}{url_path}"
        # Simpler shape used by many albums: items[guid].url_location + derivatives
        assets.update(items)
    return assets


def pick_legacy_derivative(photo: dict, assets: dict) -> str | None:
    guid = photo.get("photoGuid") or photo.get("photoGUID")
    # Derivatives often live on the photo object, with checksums pointing at assets
    derivs = photo.get("derivatives") or {}
    best_url = None
    best = -1
    for d in derivs.values() if isinstance(derivs, dict) else derivs:
        if not isinstance(d, dict):
            continue
        w = int(d.get("width") or 0)
        h = int(d.get("height") or 0)
        checksum = d.get("checksum")
        asset = assets.get(checksum) or {}
        url = None
        if asset.get("_download"):
            url = asset["_download"]
        elif asset.get("url_path") and asset.get("url_location"):
            loc = asset["url_location"]
            url = f"https://{loc}{asset['url_path']}"
        if url and (w * h) >= best:
            best = w * h
            best_url = url
    return best_url


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def season_counts(photos: list[dict]) -> dict[str, int]:
    counts = {"winter": 0, "spring": 0, "summer": 0, "fall": 0, "unknown": 0}
    for p in photos:
        s = p.get("season")
        if s in counts:
            counts[s] += 1
        else:
            counts["unknown"] += 1
    return counts


def build_site_photos_json(photos: list[dict], meta: dict) -> dict:
    items = []
    for p in photos:
        item = {
            "id": p["id"],
            "src": p["site_web"],
            "thumb": p["site_thumb"],
            "width": p.get("width"),
            "height": p.get("height"),
            "capture_date": p.get("capture_date"),
            "month": p.get("month"),
            "season": p.get("season"),
            "alt": "Baci"
            + (f", {p['capture_date']}" if p.get("capture_date") else ""),
        }
        if p.get("isPreview"):
            item["isPreview"] = True
        items.append(item)
    # Sort chronologically when dates exist; undated last, stable by id
    def sort_key(it: dict):
        return (it["capture_date"] is None, it["capture_date"] or "", it["id"])

    items.sort(key=sort_key)
    return {
        "title": meta.get("album_title") or "Baci",
        "updated": meta.get("synced_at"),
        "photos": items,
    }


def sync(album_url: str, fail_if_empty: bool = False, resume: bool = True) -> int:
    paths = default_paths()
    for key in ("archive", "site_web", "site_thumbs"):
        paths[key].mkdir(parents=True, exist_ok=True)
        if key == "archive":
            for sub in ("full", "web", "thumbs", "raw"):
                (paths[key] / sub).mkdir(parents=True, exist_ok=True)

    now = datetime.now(TZ).isoformat(timespec="seconds")
    token = cloudkit_token(album_url)
    manifest: dict[str, Any] = {
        "album_url": album_url,
        "album_token": token,
        "album_title": None,
        "album_owner": None,
        "synced_at": now,
        "timezone": "America/New_York",
        "status": "starting",
        "photos": [],
        "videos": [],
        "cover_preview": None,
        "season_counts": {"winter": 0, "spring": 0, "summer": 0, "fall": 0, "unknown": 0},
        "failures": [],
        "notes": "",
    }
    # Preserve a previously saved cover preview if present
    if paths["manifest"].exists():
        try:
            prev = json.loads(paths["manifest"].read_text())
            manifest["cover_preview"] = prev.get("cover_preview")
            manifest["album_title"] = prev.get("album_title")
            manifest["album_owner"] = prev.get("album_owner")
        except Exception:
            pass

    if not token:
        manifest["status"] = "invalid_url"
        manifest["notes"] = "Could not parse an album token from the URL."
        write_json(paths["manifest"], manifest)
        print(manifest["notes"], file=sys.stderr)
        return 2

    print(f"Resolving CloudKit share for token {token} …")
    resolved = resolve_cloudkit(token)
    photos_out: list[dict] = []
    videos_out: list[dict] = []
    failures: list[dict] = []

    if resolved.get("ok"):
        manifest["album_title"] = resolved.get("title") or manifest.get("album_title")
        print(f"Resolved. Partition {resolved['partition']}. Paging assets …")
        images, videos = query_cloudkit_pages(resolved)
        print(f"Found {len(images)} photos and {len(videos)} videos.")
        for vid in videos:
            fields = vid["fields"]
            videos_out.append(
                {
                    "guid": vid.get("recordName"),
                    "original_filename": filename_from_fields(fields),
                    "item_type": (field_value(fields, "itemType") or ""),
                    "note": "Video skipped for the still-photo site and Instagram stills.",
                }
            )
        for i, item in enumerate(images, start=1):
            fields = item["fields"]
            guid = item.get("recordName") or f"photo-{i:04d}"
            deriv = pick_highest_res(fields)
            if not deriv:
                failures.append({"guid": guid, "error": "No downloadable still-image derivative"})
                print(f"  ! {guid}: no still derivative")
                continue
            album_created = parse_album_date(
                item.get("created")
                or field_value(fields, "originalCreationDate", "addedDate", "assetDate")
            )
            dest = f"baci-{i:04d}"
            try:
                if resume:
                    existing = find_raw_path(paths, dest)
                else:
                    existing = None
                if existing:
                    print(f"  ↷ {dest} (cached {existing.name})")
                    data = existing.read_bytes()
                else:
                    print(f"  ↓ {dest} ({deriv.get('key')}, {deriv.get('width')}x{deriv.get('height')})")
                    data = get_bytes(deriv["url"])
                    raw_path = paths["archive"] / "raw" / f"{dest}.{infer_raw_ext(data, deriv.get('file_type'))}"
                    raw_path.write_bytes(data)
                rec = process_image_bytes(
                    data,
                    dest,
                    paths,
                    guid=guid,
                    original_filename=filename_from_fields(fields),
                    album_created=album_created,
                    write_outputs=not processed_complete(paths, dest),
                )
                photos_out.append(rec)
                if i % 10 == 0 or i == len(images):
                    persist_progress(paths, manifest, photos_out, videos_out, failures, "syncing")
                    print(f"    … progress {i}/{len(images)}")
            except Exception as e:
                failures.append({"guid": guid, "error": str(e)})
                print(f"  ! {guid}: {e}")
        manifest["status"] = "ok" if photos_out else "resolved_but_empty"
    else:
        print(f"CloudKit resolve failed: {resolved.get('reason')} (HTTP {resolved.get('http')})")
        print("Trying legacy Shared Streams API …")
        legacy = fetch_legacy_sharedstreams(token)
        if legacy.get("ok"):
            manifest["album_title"] = legacy.get("title") or manifest.get("album_title")
            photos = legacy["photos"]
            print(f"Legacy stream has {len(photos)} items.")
            guids = [p.get("photoGuid") or p.get("photoGUID") for p in photos]
            guids = [g for g in guids if g]
            assets = fetch_legacy_assets(legacy["host"], token, guids)
            i = 0
            for photo in photos:
                media_type = (photo.get("mediaAssetType") or photo.get("extendedMediaType") or "").lower()
                guid = photo.get("photoGuid") or photo.get("photoGUID")
                if media_type in ("video", "movie") or photo.get("duration"):
                    videos_out.append(
                        {
                            "guid": guid,
                            "original_filename": photo.get("caption") or photo.get("batchDateCreated"),
                            "note": "Video skipped for the still-photo site and Instagram stills.",
                        }
                    )
                    continue
                url = pick_legacy_derivative(photo, assets)
                if not url:
                    failures.append({"guid": guid, "error": "No derivative URL"})
                    continue
                i += 1
                dest = f"baci-{i:04d}"
                try:
                    created = parse_album_date(
                        photo.get("dateCreated")
                        or photo.get("batchDateCreated")
                        or photo.get("assetDate")
                    )
                    if resume:
                        existing = find_raw_path(paths, dest)
                    else:
                        existing = None
                    if existing:
                        print(f"  ↷ {dest} (cached {existing.name})")
                        data = existing.read_bytes()
                    else:
                        print(f"  ↓ {dest}")
                        data = get_bytes(url)
                        raw_path = paths["archive"] / "raw" / f"{dest}.{infer_raw_ext(data, None)}"
                        raw_path.write_bytes(data)
                    rec = process_image_bytes(
                        data,
                        dest,
                        paths,
                        guid=guid,
                        original_filename=photo.get("caption") or guid,
                        album_created=created,
                        write_outputs=not processed_complete(paths, dest),
                    )
                    photos_out.append(rec)
                    if i % 10 == 0:
                        persist_progress(paths, manifest, photos_out, videos_out, failures, "syncing")
                except Exception as e:
                    failures.append({"guid": guid, "error": str(e)})
                    print(f"  ! {guid}: {e}")
            manifest["status"] = "ok" if photos_out else "resolved_but_empty"
        else:
            manifest["status"] = "album_not_publicly_resolvable"
            manifest["notes"] = (
                "CloudKit records/resolve could not open this album anonymously "
                f"({resolved.get('reason')}). Legacy sharedstreams also failed "
                f"({legacy.get('reason')}). The album link may require 'Anyone with "
                "the Link' (iOS 27 Sharing Options) or Public Website (older albums). "
                "No Apple ID is used by this script."
            )
            print(manifest["notes"], file=sys.stderr)

    manifest["photos"] = photos_out
    manifest["videos"] = videos_out
    manifest["failures"] = failures
    manifest["season_counts"] = season_counts(photos_out)
    write_json(paths["manifest"], manifest)
    site_photos = photos_out
    # If the album is not readable yet, keep a landing-page cover in the
    # site manifest so the hero is not blank.
    if not site_photos and manifest.get("cover_preview"):
        cover = manifest["cover_preview"]
        name = Path(cover.get("web_path") or "web/album-cover-preview.jpg").name
        site_photos = [
            {
                "id": "album-cover-preview",
                "site_web": f"images/web/{name}",
                "site_thumb": f"images/thumbs/{name}",
                "width": cover.get("width"),
                "height": cover.get("height"),
                "capture_date": cover.get("capture_date"),
                "month": cover.get("month"),
                "season": cover.get("season"),
                "isPreview": True,
            }
        ]
    write_json(paths["site_data"], build_site_photos_json(site_photos, manifest))

    print(
        f"Done. photos={len(photos_out)} videos={len(videos_out)} failures={len(failures)} "
        f"seasons={manifest['season_counts']} status={manifest['status']}"
    )
    print(f"Manifest: {paths['manifest']}")
    if fail_if_empty and manifest["status"] != "ok":
        return 2
    return 0 if manifest["status"] in {"ok", "resolved_but_empty", "album_not_publicly_resolvable"} else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync Baci's iCloud shared album")
    parser.add_argument("--album-url", default=os.environ.get("BACI_ALBUM_URL", DEFAULT_ALBUM_URL))
    parser.add_argument(
        "--fail-if-empty",
        action="store_true",
        help="Exit with status 2 if the album cannot be read or has no photos.",
    )
    parser.add_argument(
        "--force-redownload",
        action="store_true",
        help="Re-download and re-process every asset, ignoring cached raw/web/thumbs.",
    )
    args = parser.parse_args()
    return sync(
        args.album_url,
        fail_if_empty=args.fail_if_empty,
        resume=not args.force_redownload,
    )


if __name__ == "__main__":
    sys.exit(main())
