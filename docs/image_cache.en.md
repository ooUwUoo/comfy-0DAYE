# Image Cache Preview

[中文](image_cache.zh-CN.md) | [Back to home](../README.md)

A preview node with history: every image flowing through it is archived automatically, a thumbnail strip under the main preview lets you look back, and clicking a thumbnail switches the main view. The number of visible thumbnails adapts to the node width, with page/first/last and previous/next-image buttons. The `image` output passes the input through unchanged, so the node can sit anywhere between the sampler and a save node. A **Save this** button at the top-right of the main preview writes the current image into `output/` using the official defaults (prefix `ComfyUI`, PNG + JPG). For the combined form with configurable prefix/formats/quality, see [Image Cache Preview & Save](image_cache_save.en.md) (node `0DAYE_ImageCacheSave`). This node is a **base node** and remains fully supported.

**Category:** `0DAYE`

## Inputs / Outputs

| Input | Description |
|---|---|
| `image` | Image to preview (required). Every image passing through is archived into the history cache |
| `history_key` | Advanced, default `-1`. `-1` = auto: the frontend writes the current node instance id, giving each node its own history; identical numbers make multiple nodes share one history |
| `store_full_image` | Advanced, default on. On = full mode (also store a full-resolution PNG under `user/0DAYE/`); off = lightweight mode (the original goes to the official `temp/`, wiped on restart) |
| `history_max` | Advanced, default `100`, range `1–300`, step 1. How many entries this node keeps; beyond that the oldest are dropped from this node's list (files are reclaimed by the global image pool). Lowering it shrinks the list **on the next run**; loading applies only the 300-entry hard cap, never the default 100 |

| Output | Description |
|---|---|
| `image` | The input image, unchanged (**original resolution**, independent of the cached preview size). Can feed a save node or any downstream node |

The node is registered as an output node: **it runs and records even when its output port is unconnected**.

## Panel layout

```
┌───────────────────────┐
│               [Save this]│  ← floating button, top-right of the main preview
│     main preview      │  ← resizes with the node (min ~160px)
│ 1024×1536      3/100 │  ← bottom-left: original pixel size; bottom-right badge: index / total, "· full" at cap
├───────────────────────┤
│ □ □ □ □ □ □ □ □       │  ← thumbnail strip: newest left, oldest right, current highlighted
├───────────────────────┤
│ ⏮ ‹ 1/5 › ⏭ │ ◀Prev Next▶ Clear │
└───────────────────────┘
```

- **Adaptive thumbnail strip**: thumbnails per page = strip width ÷ thumbnail width (56px + gap). Resizing the node recalculates it live and the page count follows.
- **Newest first**: after every run the view returns to the newest (page 1, image 1). A batch is fully archived, with the first image of the batch shown by default.
- **Click a thumbnail** to show that image in the main area; the badge updates accordingly.
- **Pixel-size chip**: the bottom-left of the main preview always shows the current image's **original resolution** (width×height, from the cache record — not the 1024px preview's size); hidden when empty or the entry is broken.

## Control bar

| Button | Action |
|---|---|
| `⏮` | Jump to the newest page (page 1) and show that page's newest image |
| `‹` | Previous page (newer images) |
| `›` | Next page (older images) |
| `⏭` | Jump to the oldest page (last page) |
| `◀ Prev` | Show the next newer image; auto-flips the page when needed |
| `Next ▶` | Show the next older image; auto-flips the page when needed |
| `Clear` | Clear this node's history list (with confirmation) |

**Direction of Prev / Next**: the strip is a timeline (**newest left, oldest right**, the newest image is leftmost), so "Prev" means a newer image (to the left) and "Next" means an older image (to the right). Buttons grey out at both ends.

## Save this image (writes into `output/`)

The **Save this** button at the top-right of the main preview (and the same entry in the right-click menu) writes the current image into `output/` using the save node's rules — it goes through the **same backend save path** as [Image Cache Preview & Save](image_cache_save.en.md): write the files, record them per **pixel + format**, then reclaim the cached `_p` large image (the preview and downloads switch to the file in `output/`) and drop `_f` once that pixel has PNG saved.

This node has no save widgets (`filename_prefix` / `save_png` / `extra_format` / `quality` / `embed_*` are all absent), so saving uses the official defaults: **prefix `ComfyUI` + PNG + JPEG (quality fixed at 90) + CivitAI metadata** (parameter string and LoRA embedded, sanitization on, no workflow JSON) — apart from the fixed JPG quality of 90, identical to the defaults of `0DAYE_ImageCacheSave`. To change prefix/formats/quality, use the combined node instead.

| State | Meaning |
|---|---|
| `Save this` | Nothing saved for this pixel yet; clicking writes PNG + JPG |
| `Saving…` | Request in flight (button disabled to prevent double writes) |
| `Saved` | Every format in play is already saved; clicking now reveals the file in Explorer |
| `Add jpg` / `Add webp` | Only some formats exist; clicking writes just the missing ones and never overwrites |

- After saving, thumbnails show a green "saved" dot and the badge appends "saved png/jpg"; these marks are node-type independent and survive restarts.
- Different from the right-click **Download PNG / Download JPG (browser save)** items: those only download to your machine — they never write `output/` and never record anything.
- The **Clean invalid / Clean unreferenced** control-bar buttons remain exclusive to the combined node (avoiding deletion of cache files shared across nodes).

## Right-click menu

Right-click the **main preview** or **any thumbnail** for the same actions as the native preview node (applied to the image under the cursor):

| Item | Original available (either mode) | Original expired |
|---|---|---|
| Open Image | Open the **original** (full-resolution PNG) in a new tab | Open the 1024px preview |
| Copy Image | Copy the **original** to the clipboard | Copy the preview |
| Download PNG (browser save) | Download the **original PNG with prompt/workflow metadata embedded (drag back into ComfyUI to restore the workflow)** | Falls back to the 1024px preview (file name gets `_preview`, extension follows the real bytes — possibly `.jpg`) |
| Download JPG (browser save) | **Transcode the original to JPG on the fly** (quality fixed at 90, CivitAI parameter string in EXIF) | Same fallback |
| Save to output directory (writes into `output/`) | Writes into `output/` and records it; becomes **Reveal saved file** once every format is saved | — (not shown when no source is usable) |
| Reveal in Explorer | Locate and select the cache file in the file manager (prefers the original, falls back to the preview) | Same |

**Saved images are CivitAI-readable in both formats**: the PNG original uses the tEXt `parameters` block, the JPG uses EXIF UserComment — both carry the A1111-format parameter string (positive/negative prompts, Steps/Sampler/CFG/Seed/size/model/LoRA hashes), exactly CivitAI's reading points. The PNG original additionally carries prompt/workflow for workflow restore.

**Two details about source and extension**: when downloading PNG falls back to the already-saved file in `output/` (cache original gone), the message only states the source instead of claiming workflow metadata (embedding depends on the save settings used back then); for the preview fallback the file extension follows the actual bytes of the response (`_p` is a JPG when the image has no alpha), so you no longer get JPEG bytes named `.png`.

## Full / lightweight mode

The node has an advanced option **store_full_image** (default on):

- **On (full mode)**: each group also stores a full-resolution PNG permanently under `user/0DAYE/`; right-click save gives the original with metadata; ~1–4 MB per group
- **Off (lightweight)**: only the 1024px preview is kept in `user/0DAYE/` (still carrying the CivitAI parameter string), ~tens of KB per group; **the full-resolution original goes to ComfyUI's official `temp/` directory** — within the current session you can still right-click to save the PNG original or a JPG (transcoded on the fly), and **it is wiped automatically by ComfyUI on startup and shutdown**. After a restart those history entries can only save the preview. Ideal when you want originals on demand without long-term disk cost. **Within a session each distinct image occupies disk only once**: the node shares one content-dedup index with the ImageCompare node — on a hit the file is materialized under each node's own directory as an NTFS hard link, so file names stay unchanged while the physical data is stored just once; the same image passing through both nodes, or a fixed image run repeatedly (hits even under random seeds), never duplicates disk usage.

## Capacity & disk usage

Two-level capacity; disk usage is independent of node count and workflow count:

| Level | Limit | Notes |
|---|---|---|
| Per-node history (drawer) | **100 entries** by default (`history_max`, adjustable 1–300) | A lightweight index (id + size only) per `history_key`; nodes don't affect each other |
| Global image pool | **600 groups** (override with `0DAYE_IMAGE_CACHE_POOL_MAX`, floor 100) | Shared by all nodes; overflow evicts the oldest by LRU and removes it from every node's list |

So no matter how many preview nodes or saved workflows you have, the cache directory holds at most `POOL_MAX` groups (600 by default). A node's cap never exceeds the global pool (parameter max 300, further clamped to `POOL_MAX` at runtime).

- **Truncation happens on write**: after new images are inserted, the drawer is cut to `history_max`; dropped entries leave only the node's list and their files are reclaimed by the global pool's LRU (the Clear button works the same way and never deletes files directly).
- **Load fallback**: `history_max` lives in the workflow widget rather than the index, so loading keeps at most 300 entries (`MAX_HISTORY_MAX`) instead of silently trimming to the default 100.
- **Lowering takes effect next run**: reducing `history_max` does not delete the current list immediately; the drawer shrinks on the next execution (new image or duplicate hit).

- Full mode: three files per group — large image capped at **1024px** (in-node display), thumbnail at **160px**, and a **full-resolution PNG with workflow metadata**; lightweight mode keeps only the first two in `user/0DAYE/`, with the full-resolution PNG in the official `temp/` (session-scoped, cleared on restart, not counted here). Originals from both modes take part in session-level content dedup: when pixel-identical to an ImageCompare file they share the same physical data via a hard link (file names unchanged, disk usage stays at one copy).
- Large/thumbnail files are JPEG (quality 92) without alpha, PNG with alpha.
- Rough disk usage: full mode 600 groups ≈ **0.6–2.4 GB** (depends on output resolution); lightweight mode `user/0DAYE/` side ≈ **40–120 MB**, while the `temp/` side accumulates over the session and is released when ComfyUI closes. Lower it with the `0DAYE_IMAGE_CACHE_POOL_MAX` environment variable (e.g. 300) if needed.

## Storage location

Everything lives under `ComfyUI/user/0DAYE/`, **surviving plugin updates, reinstalls and ComfyUI restarts**:

```
ComfyUI/user/0DAYE/
├── image_cache/                     # cached images ({id}_p large / {id}_t thumb / {id}_f full-res PNG)
└── image_cache_history.json         # group size index + per-node drawer lists
```

Compared with official directories:

| Directory | Written by | Characteristics |
|---|---|---|
| `temp/` | Native preview nodes; **this node's lightweight-mode originals** (`temp/0DAYE_image_cache/`, session-level hard-link dedup — one physical copy) | Wiped on ComfyUI startup and shutdown |
| `output/` | Save nodes | Kept forever, shown in the Assets panel |
| `user/0DAYE/image_cache/` | **this node** (previews/thumbnails + full-mode originals) | Survives restarts, not shown in Assets, auto-evicted by the global `POOL_MAX` (600 by default) cap |

**The Clear button only clears this node's list; it does not delete cached files** — files are a shared global pool that other nodes may still reference, so they are released only by LRU eviction beyond `POOL_MAX` groups.

## Dual-engine compatibility

The panel is pure DOM and works in both LiteGraph (legacy canvas) and Nodes 2.0 (Vue canvas), and switching engines requires no page reload. The main preview stretches with the node (min ~160px) while the thumbnail strip and control bar keep fixed heights.
