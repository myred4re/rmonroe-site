# Baci — rmonroe.com

A small, warm site for Baci: a photograph of the day (America/New_York), a gallery with a lightbox, a short About section, and a “through the years” timeline when capture dates are known.

This folder is the website. Full-resolution, EXIF-stripped JPEGs for daily Instagram posts live beside it in `/workspace/baci-photos/` (not in a `dist` or `build` folder), along with `manifest.json`.

## Photos

Photos are meant to come from the shared iCloud album:

https://photos.icloud.com/shared/album/082IqfdWNj18je9gAGCabp4Uw

To refresh them (no Apple ID required, once the album is publicly viewable):

```bash
python3 scripts/sync_album.py
```

The script:

1. Resolves the album with CloudKit’s public `records/resolve` API (and falls back to the older Shared Streams API).
2. Downloads the highest-resolution still-image derivative of each photo. Videos are listed in the manifest and skipped.
3. Converts HEIC to JPEG if needed, auto-rotates from EXIF, records `DateTimeOriginal` (or the album’s `dateCreated`) **before** stripping metadata, then writes clean JPEGs with no EXIF or GPS.
4. Saves full-res web-quality files, 1600px web versions, and 480px thumbnails under `/workspace/baci-photos/`, and copies the web/thumb versions into `images/` here.
5. Writes `data/photos.json` for the site and updates the manifest, including Northern-Hemisphere seasons (winter Dec–Feb, spring Mar–May, summer Jun–Aug, fall Sep–Nov).

The script is resumable: cached files in `/workspace/baci-photos/raw` are reused, and already-processed JPEGs are not rewritten. Use `--force-redownload` to start over. A GitHub Action in `.github/workflows/sync-album.yml` runs the script every morning.

The shared album was set to **Anyone with the Link** on 27 November 2026 and the first full sync succeeded: 660 still photos (all dated, with seasons) and 75 videos recorded in the archive manifest (videos are skipped for the site and for Instagram stills). Seasons use the Northern Hemisphere: winter Dec–Feb, spring Mar–May, summer Jun–Aug, fall Sep–Nov.

If a later sync fails, confirm the album is still set to **Anyone with the Link** (iOS 27 Sharing Options) or **Public Website** (older iOS), then run the script again.

## Local preview

```bash
python3 -m http.server 8080 --directory /workspace/rmonroe-site
```

Then open http://127.0.0.1:8080/

## Going live

Do not change email-related DNS. When this repo is published on GitHub Pages under the `myred4re` account, point the domain as follows and leave MX, TXT, autodiscover, and the other mail records alone. See the notes from the build for the exact records.
