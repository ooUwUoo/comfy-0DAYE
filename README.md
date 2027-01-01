# comfy_0DAYE

A ComfyUI custom-node pack for prompt building and image workflow utilities. Category: `0DAYE`.

**English** | [中文](README.zh-CN.md)

## Nodes

| Node | What it does | Details |
|---|---|---|
| **Split Inpaint** | Multi-region inpainting: splits the mask into connected regions, repaints each and blends back. Edit mode (Qwen Image 2.1 / Krea2) and img2img mode (SDXL etc.). | [doc](docs/split_inpaint.en.md) |
| **Text Cache** | Buffers upstream LLM prompts: freeze a good result and reuse it, manual override, trigger-word prefix, per-node history panel (append-to-txt / copy / fill-back). | [doc](docs/text_cache.en.md) |
| **Text Wildcard Processor** | Wildcard prompts + batch dispatch + LoRA random/rotation: Impact-style syntax, word lists, pick modes, sidecar trigger words, one-click batch queueing. | [doc](docs/text_wildcard.en.md) |
| **Save Image Metadata** | Saves on every run: main PNG + optional JPEG/WEBP with CivitAI-recognizable A1111 metadata auto-traced from the workflow; filename placeholders and a path-label panel. | [doc](docs/save_image_metadata.en.md) |
| **Image Compare** | In-node A/B comparison: split line / press-and-hold / opacity blend; right-click to copy or save full-resolution PNGs with workflow metadata. | [doc](docs/image_compare.en.md) |
| **Image Scaling** | Multi-purpose resize/crop: aspect-ratio dropdown × three scaling modes, 11 crop methods × 5 filters; runs with no image connected as a resolution picker. | [doc](docs/image_scaling.en.md) |
| **Image Cache Preview** | Preview + history: every image flowing through is archived, thumbnail strip with paging; two-level capacity caps keep disk usage bounded. | [doc](docs/image_cache.en.md) |
| **Image Cache Preview & Save** | Preview + save-on-demand (**recommended for new workflows**): previews by default, save the current image or auto-save with per-format dedup; includes cache cleanup tools. | [doc](docs/image_cache_save.en.md) |

The two base nodes (Save Image Metadata / Image Cache Preview) remain fully supported for existing workflows.

## Documentation

Full node documentation: [docs/README.md](docs/README.md)

## Compatibility

- Built on the official V3 node API; works on both the classic **LiteGraph** canvas and **Nodes 2.0 (Vue)**, with interchangeable workflow JSON.
- Verified minimum: **ComfyUI 0.41.0+ with frontend package 1.55+**. Older versions that cannot parse V3 nodes are not supported.

## Installation

- ComfyUI Manager: install via git URL `https://github.com/ooUwUoo/comfy-0DAYE.git`
- Manual: `cd ComfyUI/custom_nodes && git clone https://github.com/ooUwUoo/comfy-0DAYE.git`, then restart ComfyUI.

Requirements: ComfyUI 0.41.0+ (frontend package 1.55+), opencv-python, PyTorch.