# Media Repair: 2026-11-09

## Changes

- Added the verified `cdn.skroila.ru` and `cms-storage.vigbo.tech` image hosts. Exact-host, public-address and redirect checks remain enabled.
- Encode Unicode Referer URLs with httpx and remove fragments before constructing headers.
- Apply JPEG decoder downsampling before checking the decoded pixel budget. PNG limits, byte limits and Pillow decompression-bomb protection remain in place.
- Reserve one quarter of each scheduled queue batch for eligible retries; preserve backoff, leases and enabled-source filtering.
- Request gallery repair for oversized images as well as broken/non-image responses.
- Recognize a WordPress article cover only with its own matching canonical URL, article OpenGraph type and heading; do not use recommendation images.
- Added an opt-in, resumable fixed-snapshot repair command and a separate current-cover report. No catalog products are deleted or hidden.

## Execution

Code and a consistent SQLite backup were taken before deployment. Backup directory on the host: `/opt/allsewpattern-release-backups/media-fix-20261109`. Never blindly restore the whole database over newer user/payment/activity data; this backup is a forensic reference, not an automatic production rollback.

The deployed files matched the local originals before modification, after newline normalization. Only the media-related files were deployed; unrelated local payment work was not deployed. No Git commits or pushes were performed.

Media/gallery timers were temporarily paused for the main repair; both were restored. The web service was restarted to load the changes, and both web and bot services are active. The repair ran as the service user under `data/media.lock`, with two concurrent tasks. Server Retry-After/backoff and leases were not bypassed for HTTP failures. The explicit size-limit retry resets only expired-lease failures caused by the corrected local decoder limit.

Commands, from the application directory:

```sh
.venv/bin/python -m app.repair_media --database /opt/allsewpattern/data/patternhub.sqlite3 --output /opt/allsewpattern/data/media-repair-20261109
```

Default is read-only dry run. Actual execution requires `--execute` and the shared lock:

```sh
flock -w 120 data/media.lock .venv/bin/python -m app.repair_media --database /opt/allsewpattern/data/patternhub.sqlite3 --output /opt/allsewpattern/data/media-repair-20261109 --execute
```

`--retry-deferred` reinspects records previously skipped for backoff, without bypassing HTTP backoff or leases. `--retry-size-limits` retries local pixel-limit failures after the decoder fix. `--retry-source SOURCE` reinspects unresolved records of one source after a parser fix. The output directory fixes the original snapshot; choose a new directory for a new snapshot.

## Results

All **1,096** original retry assets were processed:

- 658 original URLs now have usable cached files.
- 16 failed assets were replaced with validated images from the same product's page/gallery.
- 20 assets are no longer referenced by the active enabled catalog.
- 402 original assets still have no usable replacement. These include secondary/shared images and are NOT 402 missing product covers.

Among **553** affected active products, **409** have an existing working cached cover and **144** remain without one: EasySew 132, SELFTAILOR 10, Latelye 1, Neovima 1. The 409 count describes final availability, not 409 newly created covers. Existing good fallbacks are preserved.

Every remaining product's original image recorded HTTP 404. For 131 products, tested alternatives also returned 404. The other 13 pages were manually rechecked: four EasySew pages expose only their broken main image, and nine SELFTAILOR pages expose no own product gallery. Recommendation photos were deliberately not substituted. This is current observed source availability, not a claim of permanent loss or an exhaustive search of the Internet.

Detailed artifacts are in ignored local `data/media-repair-20261109/` and the same data directory on the server: snapshot.json, results.json, current-cover-report.json, missing-covers.csv and manual-review.json. The local remaining-covers.md lists all 144 product IDs, names and source links. The dashboard retry counter includes gallery/history assets, not just missing active covers; it will not equal 144.

## Verification

- Full local suite: **342 tests passed**.
- Focused media/repair tests: **27 passed**.
- `git diff --check` passed.
- Deployed six code files match local SHA-256 hashes.
- Public metadata endpoint: HTTP 200.
- Recovered product 34165 image endpoint: HTTP 200, valid 384x288 WebP.
- Web, bot, media timer and gallery timer: active after verification.

Reports must keep permanent-source evidence separate from temporary failures, unsupported page layouts and safety limits. No global error count should be reported as a count of irrecoverably missing covers.
