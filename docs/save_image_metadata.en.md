# Save Image Metadata

[中文](save_image_metadata.zh-CN.md) | [Back to README](../README.md)

Saves a main PNG plus an optional sidecar JPEG/WEBP (at most two formats, **no preview window** — connect an official Preview Image node if you want a preview) with CivitAI-recognizable A1111 metadata. Prompts, sampler settings, model and LoRAs are traced statically from the workflow (without triggering execution); model hashes are cached in `.sha256` sidecar files so they are computed only once.

This is a **base node** (save on every run) and remains fully supported; for preview + save-on-demand in one node use [`0DAYE_ImageCacheSave`](image_cache_save.en.md) (both share the same save ledger).

**Category:** `0DAYE`

## Inputs

| Input | Description |
|---|---|
| `images` | Images to save (passthrough) |
| `filename_prefix` | Filename prefix (default `image`). Supports the official `%date%` / `%batch_num%` placeholders plus `%seed% %steps% %cfg% %sampler% %scheduler% %denoise% %model% %width% %height% %prompt%`, and percentage truncation forms such as `%model20%` (first 20% of the model name's length; `%prompt15%` / `%sampler12%` / `%scheduler8%` likewise; any value 0–100, decimals allowed). Invalid characters become `-`, missing values become `unknown` |
| `save_png` | Write the main PNG (default on) |
| `extra_format` | Sidecar format: `不保存` (none) / `JPEG` / `WEBP` (default JPEG) — at most two formats total |
| `mode` | `CivitAI 元数据` (CivitAI metadata, default) / `原生 ComfyUI` (native ComfyUI) — see below |
| `embed_parameters` | Embed the A1111 parameter string into the PNG (`tEXt parameters`) |
| `embed_lora` | Include LoRA info (inline `<lora:...>` tags + `Lora hashes:`) |
| `embed_workflow` | Embed the workflow into the PNG (default **off**) |
| `save_workflow_json` | Save a standalone workflow JSON file (default **off**): named after the image with a `.json` extension, in UI format (draggable back into ComfyUI); sanitized with the same rules as the PNG-embedded workflow |
| `sanitize` | Redact secrets and path usernames before saving (default on) |
| `quality` | JPEG/WEBP quality: an integer input (1–100, default 85; PNG lossless is unaffected). Reference tiers: ultra-high 95, high 85, normal 78 |
| `positive_node_id` / `negative_node_id` | `-1` = auto. Set a node ID to read the prompt from that node's text widget |
| `sampler_node_id` | `-1` = auto. Set a node ID to treat that node as the sampler — seed/steps/cfg/sampler/scheduler and model/LoRA are all derived from it |
| `seed_override` / `steps_override` | `-1` = keep the traced value. `seed` applies when ≥ 0, `steps` applies when > 0 |
| `model_node_id` | Model fallback node ID (-1 = auto-trace via the sampler's model chain). Set it to a node like rgthree Power Lora Loader or a Checkpoint loader to scan models/LoRAs from that node onward |
| `lora_node_id` | Independent LoRA fallback node ID (-1 = follow `model_node_id`/sampler chain). Set a node ID to additionally scan LoRAs from that node (including its `lora_stack`/`optional_lora_stack` links); results are merged with the model-chain scan and de-duplicated — useful when the LoRA loader is not on the model chain |
| `lora_override` | LoRA list, one per line; supports `name:weight` or `<lora:name:weight>` (weight defaults to 1.0) |
| `positive_text` / `negative_text` | Optional socket-only inputs that supply the prompt text directly |

Override priority: manual inputs (the overrides above plus `positive_text` / `negative_text`) > node-ID fallback (`positive/negative/sampler_node_id/model_node_id/lora_node_id`) > automatic tracing.

**Advanced options folding**: 13 inputs — `quality`, `sanitize`, `embed_parameters`, `embed_lora`, `embed_workflow`, `save_workflow_json`, `seed_override`, `steps_override`, `lora_override`, `positive_node_id`, `negative_node_id`, `sampler_node_id`, `model_node_id` — are collapsed by default behind the "Show advanced inputs" button at the bottom of the node (Nodes 2.0 canvas only; the legacy LiteGraph canvas shows everything flat, unaffected). `filename_prefix`, `save_png`, `extra_format`, `mode` and `lora_node_id` stay visible.

## Outputs

`images` (passthrough) and `parameters` (the A1111 parameter string actually written). The node has **no preview window** (that stays unchanged: the `ui` payload only carries a single `filename_prefix` string entry so the front-end gets the "node executed" notification — it never renders an image preview).

## Metadata Modes (`mode`)

| Mode | Behavior |
|---|---|
| `CivitAI 元数据` (default) | Writes the A1111 parameter string and embeds it according to the toggles below |
| `原生 ComfyUI` | Identical to the official Save Image — the PNG embeds only `prompt` + workflow (forced); the parameter string and EXIF are never written; the embedding toggles have no effect |

## Extraction Mechanism

Fully static — reads the hidden prompt graph, never triggers execution.

- **Sampler detection**: nodes whose inputs include one of `positive` / `negative` plus `cfg` plus `seed` / `noise_seed` (covers KSampler / Advanced / SamplerCustom and wrappers); a BFS upward from this node takes the nearest match.
- **Parameters** (`seed` / `steps` / `cfg` / `sampler_name` / `scheduler` / `denoise`): follow same-named input links (Seed node, KSamplerSelect) and structural links (`sampler` / `scheduler` / `sigmas` / `guider`, e.g. BasicScheduler), depth ≤ 5, falling back to the target's value widget.
- **Text**: `text`-type widgets of encoder nodes are read directly; `conditioning` / `positive` / `negative` structural links go one level deeper (FluxGuidance chains). `text` / `prompt` links only follow to Text Cache — the node's latest actual runtime output (this pass's final output, including the trigger-word prefix) is read first, falling back to the static `override_text` only when it is empty; LLM nodes are not traced (the wrong widget would be read and left empty — instead set `positive_node_id` or wire `positive_text`). ConditioningZeroOut is treated as empty.
- **Model / LoRA**: walk the sampler's `model` link linearly (nearest → farthest = application reversed; reversing gives the application order); recognise `ckpt_name` / `unet_name` / `lora_name` widgets. Hash = first 10 hex chars of sha256 (AutoV2). **File lookup order**: ① exact match on the widget value → ② retry with each model extension appended (`.safetensors/.sft/.ckpt/.pt/.pth/.bin/.gguf/.pt2/.pkl`) → ③ match against the `folder_paths.get_filename_list` listing keyed by "filename without extension" (case-insensitive, slash-insensitive, subdirectory may be omitted). Steps ②③ exist because LoraManager widgets and `<lora:name:weight>` tags carry **no `.safetensors`**, while ComfyUI's `get_full_path` only does an exact `isfile` check and never appends extensions. **Hash lookup order**: `user/0DAYE/model_hashes` sidecar → `<file>.sha256` next to the model → `<without extension>.sha256` (LoraManager / WebUI previewer style, e.g. `Turbo-ANIMA-v4.sha256`) → only if none exist is the file hashed once and the sidecar written.

## Sanitization (`sanitize`)

- JSON key-name substring match (api_key / token / secret / password / authorization / cookie …; whitelisted names such as `max_tokens` are not touched)
- String values are additionally scanned for token formats: sk- / sk-proj- / sk-ant-, hf_, gh*_ / github_pat_, AIza, AKIA, xox?-, r8_, JWT, Bearer headers, sensitive URL query params (`?api_key=…`)
- Absolute path usernames (`C:\Users\xxx` / `/home/xxx` → `[USER]`, keeping the rest of the path)
- Applied to the embedded prompt / `extra_pnginfo` (structure preserved, still draggable back) and to the parameter string itself; replaced with `[REDACTED]`

## Written Format (what CivitAI reads)

- A1111 parameter string: positive prompt + inline ` <lora:filename:weight>` tags → `Negative prompt:` line → `Steps:, Sampler:, CFG scale:, Seed:, Size: WxH, Model hash:, Model:, Denoising strength:, Lora hashes:` field lines (missing fields are skipped; `denoise=1` is omitted; both LoRA blocks are dropped when `embed_lora` is off)
- **LoRA names are filenames only**: every `<lora:…>` tag and every `Lora hashes:` entry drops directories (`\` or `/`) and extensions such as `.safetensors`. Tags already present in the prompt (from the wildcard node, LoraManager's full-path mode, or typed by hand) are normalized right before writing, and a LoRA found by the static scan is never appended twice. This is the common Civitai/A1111 form and keeps your local folder layout out of the image metadata. `Model:` is filename-only as well (the trade-off: same-named LoRAs in different subdirectories collapse into one tag — rename the model file when you need to tell them apart).
- **Where `Lora hashes:` entries come from**: ② LoRAs found by the static scan (model chain + LORA_STACK side links) plus ① a fallback that picks up every `<lora:…>` tag in the positive prompt (LoraManager's "LoRA Text Loader" keeps LoRAs inside its `text` tags, which the scanner cannot read — without this fallback the hash field would be missing entirely). Deduplication uses the lowercase filename-without-extension, and **weights/order of existing entries are never touched** (tag weights always follow what the prompt says); entries added by the fallback take their weight from the tag (`<lora:a:0.03>` → 0.03, the `:clip` second weight and LBW sections do not affect it, a missing weight means 1.0). The format is fixed as `Lora hashes: "name: 10-hex, …"` (no `sha256:` prefix — that is the form A1111-written files use and CivitAI recognizes).
- PNG: `tEXt parameters` (when `embed_parameters` is on); when `embed_workflow` is on or in native mode, `prompt` + each `extra_pnginfo` key are embedded per the official SaveImage convention (draggable back into ComfyUI to restore the workflow)
- JPEG/WEBP: EXIF UserComment (0x9286), encoded like piexif/A1111 (ASCII prefix or UNICODE prefix + UTF-16 with BOM); the ~64KB EXIF segment limit means the workflow is not embedded. Both formats of the same image share one counter.
- Standalone workflow JSON (when `save_workflow_json` is on): named after the image with `.json` extension, content taken from `extra_pnginfo.workflow` (UI format, draggable back to restore); sanitized via `_sanitize_obj` (same rules as the PNG embedding); write failures only log a warning and do not abort.

## Path Labels (front-end panel below `filename_prefix`)

The panel has two states — collapsed (56px) and expanded (140px, toggled by `▾ 展开` / `▴ 收起`). **Collapsed (the default) shows only the header row and two dropdowns** — "最近使用" (Recent) and "我的模板" (My Templates). Picking an entry **writes it straight into the `filename_prefix` box above** — no more "load into draft, then apply". Label selection and the draft editor live inside the expanded state. (Heights match in both engines — legacy LiteGraph and Nodes 2.0 — and both dropdowns are fully visible when collapsed.)

- **Two dropdowns**: `最近使用 (n) ▾` (recorded on every real run and on every apply, max 10) and `我的模板 (n) ▾` (max 10, each row has a `删` delete button). Every entry shows the full path (wrapped), so nothing is truncated the way a native `<select>` was; one click applies it immediately.
- **Expanded state**: the draft editor comes first (`Ctrl+Enter` equals clicking 「应用」), and below it one row with `标签 (n) ▾` + 「应用」 + 「存模板」 side by side (the label button takes the remaining width, so its text is never ellipsized).
- **The label dropdown**: built-in placeholders and your own labels are one ordered list — `%seed%`, `%model40%`, `/myfolder` all live in it, and every entry is editable:
  - **Click a label = insert into the draft and close the popup**: at the caret when the edit box has focus, otherwise at the caret position you last left it (only falling back to the end when nothing is remembered). The draft updates visibly and the orange `● 未应用` badge lights up until you press 「应用」. It never overwrites the whole path.
  - **Drag to reorder**: press and slide any row to a new position; the order is saved automatically (it is still your order next time).
  - **`✎` edit**: rename in place (Enter saves, Esc cancels, blur also saves), up to 200 characters; renaming onto an existing label merges them instead of creating a duplicate.
  - **`×` delete**: remove any label, built-in placeholders included; `恢复默认` (restore defaults) at the bottom appends the missing built-in placeholders back at the end without touching other labels.
  - **`＋ 新建标签`**: add a custom label (max 40 in total, de-duplicated).
- **Draft & apply**: 「应用」 writes the draft into `filename_prefix` and records a "recent" entry; an orange `● 未应用` badge lights up in the header while there are unapplied edits.
- **存模板** stores the current draft as a template (max 10) that can then be applied with one click from the dropdown.
- **New nodes auto-fill** the most recently used prefix (falls back to the default `image` when there is no history); loading a workflow always keeps its saved value. Nodes in older workflows still holding the previous default `ComfyUI_Meta` are switched to `image` on load — user-customized values are never touched.
- The default value `image` is never recorded. Data is persisted to `ComfyUI/user/0DAYE/save_image_metadata_prefix.json` (three arrays: recent / templates / ordered label list; survives plugin updates and reinstalls). Older files only carry the "custom labels" array — on load it is merged with the built-in placeholders into the new list, with your own labels preserved at the end. If the backend route is unavailable the panel degrades to in-memory state and saving itself is unaffected.

## Known Limits

- Runtime-generated text (LLM, …) cannot be traced statically → set `positive_node_id`, or wire `positive_text` / `negative_text`. **Exception: the Text Cache node** — its latest actual runtime output is read automatically (the cache runs upstream of the sampler, so the same pass already has this round's final text including the `prefix` / `trigger_text` trigger words; no second run needed); the static `override_text` is used only as a fallback when the cache did not execute in this pass
- Third-party LoRA loaders already supported (auto-traced, no config): standard `LoraLoader` / WAS `LoRA Loader`, rgthree `Power Lora Loader`, LoraManager `Lora Loader (LoraManager)` / `LoRA Text Loader` / `Lora Randomizer` / `Lora Stacker` (incl. LORA_STACK passthrough and `lora_stack` link following) — on the sampler's model chain or via LORA_STACK side links; easy-use `easy loraStack` / `easy loraSwitcher` (followed via the `optional_lora_stack` link from `easy loraStackApply` / `easy fullLoader`; stacks can be chained, upstream applies first, `toggle` off disables that level; the switcher captures only the `select`-ed slot), and the LoRA axis of easy `xyPlot` (`XY inputs: Lora` node followed via `x_values` / `y_values` links); LoraManager `Lora Cycler` / `Lora Pool` pick entries at runtime (random/cycled) with no static list — fill `lora_override` manually; for other loaders use `model_node_id` or `lora_override`
- Unusual wrappers may hide sampler settings / model / LoRA → set `sampler_node_id` (sampler), `model_node_id` (model source), or `lora_node_id` (LoRA source, when the LoRA loader is not on the model chain), or use `seed_override` / `steps_override` / `lora_override`
- With several independent sampling pipelines the sampler nearest to this node is used; `sampler_node_id` overrides that inference
- The first model-hash computation reads the whole model file (a few seconds); later runs hit the sidecar cache. For LoRAs only the entry whose file cannot be located is skipped (deleted/renamed file) while the rest are written; when not a single hash can be produced the whole `Lora hashes:` line is omitted (CivitAI then guesses names from the prompt tags)
