# Image Cache Preview & Save

[中文](image_cache_save.zh-CN.md) | [Back to home](../README.md)

The combined form of the two base nodes **Image Cache Preview** and **Save Image Metadata**: every image flowing through is archived into a paged drawer history, **nothing is written to `output/` by default**, and when you see a keeper you click **Save this image** on the main preview to write it out with this node's save settings. Both base nodes stay fully supported and are not deprecated (existing workflows rely on them); this node sits alongside them — pick whichever fits.

**Category:** `0DAYE`

## Relationship to the base nodes (side by side, pick as needed)

| Node | Role |
|---|---|
| `Image Cache Preview` (`0DAYE_ImageCachePreview`) | Base node: preview + cache only, never writes to disk |
| `Save Image Metadata` (`SaveImageMetadata`) | Base node: save only, no preview panel (writes on every run) |
| **This node** (`0DAYE_ImageCacheSave`) | Preview + pick-and-save + optional auto-save in one node (**recommended for new workflows**) |

All three share the same global image pool (600 groups) and the same pixel+format save ledger, so mixing them never duplicates disk usage: images cached by the base node show up as **Saved** here, and formats added here are recognized by the base node too.

## Inputs / Outputs

Core inputs (visible on the node):

| Input | Default | Description |
|---|---|---|
| `images` | — | Images to preview/save, batch supported; cached one by one and written on demand |
| `filename_prefix` | `ComfyUI` | Filename prefix, default `ComfyUI` (same as the official SaveImage: written directly to the `output/` root as e.g. `ComfyUI_00001_.png`, no subfolder); **an empty or whitespace-only value is treated as `ComfyUI`**; subfolders and placeholders are supported too (see below). The path-label panel (recent / my templates / labels) sits below it |
| `save_to_disk` | **off** | Auto-save master switch: off = only the preview cache is written; on = every image is also written to `output/` with the settings below (one write per unique pixel) |
| `save_png` | on | Main PNG (lossless; the only format that can embed a full ComfyUI workflow) |
| `extra_format` | `JPEG` | Sidecar format: `不保存` (none) / `JPEG` / `WEBP`, at most two formats per image |

Advanced inputs (all collapsed under "advanced"):

| Input | Default | Description |
|---|---|---|
| `quality` | `85` | JPEG/WEBP quality 1–100 (PNG is lossless and unaffected) |
| `mode` | `CivitAI 元数据` | Switch to `原生 ComfyUI` for official Save Image behavior (PNG embeds workflow only, no parameter string) |
| `embed_parameters` | on | Embed the CivitAI/A1111 parameter string (PNG `parameters` tEXt / JPEG·WEBP EXIF UserComment) |
| `embed_lora` | on | Include `<lora:name:weight>` tags and Lora hashes in the parameter string |
| `embed_workflow` | off | Embed the workflow JSON in the PNG (draggable back into ComfyUI) |
| `save_workflow_json` | off | Also write a standalone same-name `.json` workflow |
| `sanitize` | on | Redact secrets before writing (API keys / tokens / passwords → `[REDACTED]`) |
| `positive_node_id` / `negative_node_id` / `sampler_node_id` | `-1` | Fallback sources for prompts / sampler settings: -1 = auto-trace, or a node id |
| `seed_override` / `steps_override` | `-1` | Manual seed / steps override (highest priority) |
| `model_node_id` / `lora_node_id` | `-1` | Fallback starting points for model / LoRA scanning |
| `lora_override` | empty | Manual LoRA list (one per line, `name:weight` or `<lora:name:weight>`) |
| `positive_text` / `negative_text` | empty | Optional STRING inputs, take priority over auto-extraction |
| `history_key` | `-1` | `-1` = auto (frontend writes the node instance id, each node isolated); the same number shares one history between nodes |
| `store_full_image` | **on** | On = full mode (full-resolution PNG kept permanently in `user/0DAYE`); off = lightweight mode (original goes to the official `temp/`, wiped on restart) |
| `history_max` | `100` | Per-node history cap, range 1–300, step 1 (see "Capacity") |

| Output | Description |
|---|---|
| `images` | The input images, unchanged (**original resolution**), safe to feed downstream |
| `parameters` | The A1111 parameter string that was actually written (empty when metadata is disabled) |

The node is registered as an output node: **it runs and archives even when its output port is unconnected**.

## Panel

```
┌───────────────────────────────┐
│                    [Save this]│  ← floating button, top-right of the main preview
│         main preview   Saved   │  ← "3/100" badge; switches to "Saved" after a save
│                Auto-save: on   │  ← only when save_to_disk is on
├───────────────────────────────┤
│ □ □ □ □ □ □ □ □               │  ← newest left, "saved" dot on archived thumbnails
├───────────────────────────────┤
│ ⏮ ‹ 1/5 › ⏭ │ ◀Prev Next▶ Clear Clean unreferenced │
└───────────────────────────────┘
```

Paging, previous/next-image and clear behave exactly like **Image Cache Preview** (thumbnails per page adapt to node width; new images show the newest first). The main preview normally loads the 1024px preview (`_p`) and **never depends on the full-resolution original**; while auto-save is on (whatever formats are selected) no `_p` is written at all and the main view reads the saved file in `output/` instead. So neither a cleaned original nor a missing `_p` leaves a blank preview.

If that `output/` file is deleted manually, the entry is **kept** and greyed out as **Invalid** with an explicit message on click; the **Clean invalid (N)** action removes such entries (and their thumbnails) after confirmation — never silently.

The node has two tabs, **Preview** and **Save settings**: the preview tab holds the panel and cache options, the save tab holds the filename prefix (with its helper) and save parameters. The preview tab is the default and the active tab is remembered with the workflow. Both Nodes 2.0 and the classic canvas are supported, and the preview image stretches with the node height.

## One-click save

Three entry points, acting on the current main image or the right-clicked thumbnail:

| Entry point | Behavior |
|---|---|
| **Save this** button (top-right of the main preview) | Writes to `output/` with the current node settings; the button becomes **Saved** and shows the path. If only some formats exist it reads **Add jpg/…** and clicking writes only the missing ones |
| Right-click → **Save to output directory (writes into output)** | Same as above (distinct from **Download PNG / Download JPG (browser save)**, which only save to your machine and never touch `output/`) |
| Thumbnail **saved** dot | Status marker only; hover shows the path and saved formats (e.g. "saved png/jpg"), noting when the cached original has been cleaned |

Saving uses the node configuration **at click time**: prefix/subfolder, placeholders, formats (PNG plus optional JPEG/WEBP), quality, parameter/LoRA/workflow embedding, standalone JSON and sanitization. The core increments same-name counters automatically, so existing files are never overwritten.

The right-click **Download JPG (browser save)** transcode also uses this node's `quality` widget (the same menu item on the base preview node has no such widget and uses a fixed quality of 90, matching the JPG its **Save this** writes). The download extension follows the actual bytes of the response (the preview fallback may be `.jpg`), so JPEG bytes are never named `.png`.

## Deduplication

- **Keyed by pixel + format**: all cache groups in the plugin share one ledger, and each image (pixel hash) is written **once per format** (PNG / JPG / WEBP). Formats already saved are skipped; missing ones can be added later (a JPG-only image shows **Add png**).
- Ledger: `ComfyUI/user/0DAYE/image_cache_saved.json`; it records files per format and the saved state survives restarts (old `files`-style ledgers are migrated by file extension on load).
- **The cached full-resolution original is deleted only once the image has been saved as PNG** (`_f`, including the lightweight-mode copy under `temp/`) — it may still be needed to add other formats. JPG/WEBP-only saves keep `_f` until a PNG is written.
- **After the image has been saved in any format (PNG/JPG/WEBP), only the thumbnail stays in the cache**: the 1024px preview `_p` is reclaimed for every group of that pixel, and the main view / right-click downloads read the saved file in `output/` instead (`po` reference, PNG → JPG → WEBP priority, no re-encoding). If that output file is later deleted the entry is honestly marked broken (`pv=0`) — neither the `_t` thumbnail nor `_f` is used as a substitute. Thumbnails and drawer entries always stay.
- **Files already in `output/` are never touched**.
- If a recorded output file is deleted manually, that format counts as unsaved and can be saved again.
- The ledger holds at most **5000 entries**; beyond that the oldest records are trimmed (only the "saved" mark is dropped, output files are untouched).
- When several drawers share the same pixels, every group referencing them is marked with the saved formats together, so there is never a clickable button whose original is already gone; when all formats exist, clicking only shows the path and never writes another copy.

## Auto-save (`save_to_disk`)

- Off (default): the run only writes the preview cache and **does not touch `output/` at all**.
- On: after caching, every image is written to `output/` and shares the same dedup ledger as one-click save. An **Auto-save: on** chip stays visible on the panel so a run cannot silently fill the disk.
- If `save_png` is off and `extra_format` is `不保存` (none), auto-save is skipped with a warning.
- **With PNG auto-save on, no full-resolution original is cached** (PNG goes straight to `output/`), saving a whole copy of disk; if that write fails the `_f` original is written back to the cache so other formats can still be added later.
- **Whenever auto-save is on (any format), no cached preview `_p` is written** — only the thumbnail `_t` — and the main view / right-click downloads read the saved file in `output/` (cached original first, `output/` as fallback). If no readable output file was produced, `_p` is written back so the panel never shows a dead entry. JPG/WEBP-only saves still keep `_f` for a later PNG.
- Auto-saves use the same "PNG already saved" rule for cleaning the cached original; later runs skip formats that already exist.

## Capacity: `history_max` and the image pool

Two capacity levels:

| Level | Limit | Description |
|---|---|---|
| Per-node history (drawer) | **100** by default (`history_max`, adjustable **1–300**, step 1) | One lightweight index per `history_key`; nodes do not affect each other |
| Global image pool | **600 groups** (override with `0DAYE_IMAGE_CACHE_POOL_MAX`, minimum 100) | Shared by all nodes; LRU eviction removes the oldest and detaches them from every drawer |

- **Truncation happens on write**: after inserting new images, the drawer is cut to `history_max`; dropped entries only leave the node's list (their files are reclaimed by the global pool, not deleted per node).
- **Loading only applies the 300 hard cap**: `history_max` lives in the workflow widget and is not stored in the index, so loading keeps at most `MAX_HISTORY_MAX` (300) entries instead of trimming to the default 100, which would silently lose history.
- **Lowering takes effect on the next run**: reducing `history_max` does not immediately delete the current list; the drawer shrinks on the next execution (new image or duplicate hit).
- The 300 parameter cap is further clamped by `POOL_MAX` at runtime, so a node never exceeds the global pool.
- Rough disk usage: full mode, 600 groups ≈ **0.6–2.4 GB** depending on output resolution; lightweight mode ≈ **40–120 MB** under `user/0DAYE/` plus `temp/` usage that is released when ComfyUI closes.
- Because originals are cleaned up once the image has been saved as PNG, real usage is usually below these upper bounds when you save frequently (PNG auto-save never writes `_f` in the first place).

## Clean unreferenced / Clean invalid

Both cleanup actions **ask the backend for a count first and only run after you confirm; nothing is deleted silently**:

- **Clean unreferenced** (evaluated across every workflow): deletes groups that are **not referenced by any drawer in any workflow** *and* whose **original was already saved or is already gone**. Unreferenced groups whose original still exists and were never saved are kept, so images you have not reviewed yet are never deleted.
- **Clean invalid (N)**: removes entries **of this node** whose main image source is gone (the file in `output/` was deleted), together with their thumbnails; the button is greyed out when nothing is invalid. Groups still referenced by other drawers only lose this reference, never their files.
- Neither ever **touches files already saved in `output/`**.

This is useful after long use to reclaim "saved and no longer needed for review" caches, or lightweight-mode entries whose originals were lost on restart.

## Placeholders and filename sanitization

Supports the official `%date:yyyy-MM-dd%` and `%batch_num%`, plus the plugin extensions `%seed% %steps% %cfg% %sampler% %scheduler% %denoise% %model% %width% %height% %prompt%` and percentage truncation such as `%model20%`.

- One-click save expands placeholders from **that image's own metadata snapshot** (saving an older image after editing the prefix still uses the seed/model captured at run time).
- `%batch_num%` becomes `0` for manual saves; `%date%` expands at **click time**.
- Expanded values are sanitized: Windows-illegal characters `<>:"/\|?*` and control characters become `-`, leading/trailing spaces and dots are stripped; each segment is capped at 80 characters, subfolders at 4 levels and the whole prefix at 150 characters; if the result is empty it falls back to the default `ComfyUI` prefix.
- Auto-save and one-click save use the same rules.

## Storage

```
ComfyUI/user/0DAYE/
├── image_cache/                     # cached images ({id}_p preview / {id}_t thumb / {id}_f full-res PNG)
├── image_cache_history.json         # group index + per-node drawer lists (incl. po saved file, np no-preview flags)
└── image_cache_saved.json           # saved ledger (pixel hash → output-relative paths per format), max 5000
```

Saved images live under `ComfyUI/output/`: the default `ComfyUI` prefix writes directly to the root (e.g. `ComfyUI_00001_.png`), an empty prefix is treated as `ComfyUI`, and a prefix with subfolders writes into those subfolders. Files are permanent and appear in the Assets panel. Lightweight-mode originals live in `ComfyUI/temp/0DAYE_image_cache/` and are wiped on restart.

## Renderer compatibility

The panel is pure DOM and works on both LiteGraph (classic canvas) and Nodes 2.0 (Vue canvas); switching renderers needs no page reload.
