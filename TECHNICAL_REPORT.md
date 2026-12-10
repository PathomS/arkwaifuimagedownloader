# Arkwaifu crawler inspection report

Inspected with Playwright and Chromium on 2026-12-11. The public `robots.txt` allows crawling. That is a crawl directive, not a statement about asset reuse rights.

## Observed page structure

- Chapter URL `https://arkwaifu.cc/EN/scores/mainline/setid_mainline_3_3` returns HTTP 200 with title `Arkwaifu | Critical Phase Transition`. It contains 24 story links beneath the chapter path. No chapter pagination control was observed.
- Subchapter pages render asset-category sections. Before expansion, the first tested subchapter exposed 16 image cards. Clicking its category controls reveals all 32: 2 illustrations, 8 backgrounds, and 22 characters. The second tested subchapter exposes 37 cards when expanded. Cards link to `/EN/assets/narrative/<category>/<asset-id>` and contain lazy-loaded thumbnail images under the CDN `/thumbnail/` path. Thumbnail dimensions are presentation sizes, not original metadata.
- The crawler expands category “Show all” controls before collecting cards, then scrolls the page to trigger native lazy loading. Detail URLs are deduplicated, and subchapter occurrences are recorded separately so shared assets appear in each relevant folder.
- Detail pages expose an explicit `a[download]` original-file control. The full-resolution image and download link point to the CDN `/ART/<revision>/composition/<category>/<filename>.png` path. The crawler uses that observed link and never derives an original URL from a thumbnail.
- Three originals were fetched and validated: `73_i01_1.png` (1600 x 900, 1,696,532 bytes), `bg_black.png` (1024 x 576, 3,689 bytes), and `avg_npc_082#1$1.png` (1024 x 1024, 322,662 bytes). All returned HTTP 200 with `image/png`, valid PNG signatures, and RGBA color type.

## Hydration timing correction

Detail pages initially render a generic shell without the download control, then add the control after client-side hydration. The crawler waits up to 15 seconds for `a[download][href]` before marking an asset unresolved. This fixed 114 false unresolved entries from the first run.

## Full chapter verification

The final crawl found 1,596 subchapter/card occurrences across 24 subchapters and 598 unique detail URLs. All 598 originals completed successfully. Shared files are placed in each subchapter folder where their cards appear. The example `main_17_level_st_17-01` now contains 32 files, matching its expanded card count; all 24 folders matched their recorded occurrence counts.
