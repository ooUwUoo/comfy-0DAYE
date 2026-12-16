# -*- coding: utf-8 -*-
"""
图像缓存预览 + 保存（ImageCacheSave）—— comfy_0DAYE

定位：`0DAYE_ImageCachePreview`（抽屉式历史预览）与 `SaveImageMetadata`（CivitAI 元数据
落盘）的高级整合版。旧两个节点原样保留，本节点只新增能力，不替代。

行为（2026-12-16 用户确认）：
  ① 执行时默认只进缓存预览，不写 output（save_to_disk 默认关）；
  ② 预览面板大图右上角「保存这张」/ 右键「保存到输出目录」可把某一张按本节点当前
     widget（filename_prefix 子目录 + 占位符、格式、画质、元数据/工作流嵌入、脱敏）
     单独写进 output；命名/计数完全走 get_save_image_path 既有机制，不另起一套；
  ③ save_to_disk 打开时在 execute 里逐张自动落盘；「已保存」账与手动保存共用，
     同一像素哈希只写一次，重复点击/重复运行都不重复占盘；
  ④ 保存成功后只删缓存侧全分辨率原图 _f（含同像素的所有组），_p/_t 与抽屉条目保留，
     output 已保存文件绝不动（见 image_cache_preview.drop_full_by_px）。

与旧节点的关系：
  - 缓存写入复用 image_cache_preview.cache_image_batch（同一抽屉/池/像素去重）；
  - 落盘复用 save_image_metadata.write_image_files（同输入同字节）；
  - 参数串生成复用 _extract_info / build_parameters / sanitize 同一管线。
"""

import json
import os
import re
import threading

import numpy as np
from PIL import Image

import folder_paths
from comfy.cli_args import args
from comfy_api.latest import io

try:
    from .image_cache_preview import (
        DEFAULT_HISTORY_MAX,
        MAX_HISTORY_MAX,
        cache_image_batch,
        drawer_items,
        drop_full_by_px,
        group_file,
        group_info,
        is_saved,
        mark_saved,
        retry_saved_full_cleanup,
        saved_files,
    )
    from .save_image_metadata import (
        _apply_filename_placeholders,
        _extract_info,
        _parse_lora_override,
        _resolve_text,
        _sanitize_obj,
        _sanitize_text,
        build_parameters,
        write_image_files,
    )
except ImportError:  # pragma: no cover - 测试环境无包上下文时回退绝对导入
    from image_cache_preview import (
        DEFAULT_HISTORY_MAX,
        MAX_HISTORY_MAX,
        cache_image_batch,
        drawer_items,
        drop_full_by_px,
        group_file,
        group_info,
        is_saved,
        mark_saved,
        retry_saved_full_cleanup,
        saved_files,
    )
    from save_image_metadata import (
        _apply_filename_placeholders,
        _extract_info,
        _parse_lora_override,
        _resolve_text,
        _sanitize_obj,
        _sanitize_text,
        build_parameters,
        write_image_files,
    )

try:
    from .shared_temp_store import pixel_hash_u8
except ImportError:  # pragma: no cover
    from shared_temp_store import pixel_hash_u8

DEFAULT_PREFIX = "ComfyUI"  # 与官方 SaveImage 一致：直接写 output 根目录，如 ComfyUI_00001_.png

# 节点 widget 的默认值（一键保存请求缺字段时按这里兜底，与 schema 保持一致）
_DEFAULTS = {
    "prefix": DEFAULT_PREFIX,
    "save_png": True,
    "extra_format": "JPEG",
    "quality": 85,
    "mode": "CivitAI 元数据",
    "embed_parameters": True,
    "embed_lora": True,
    "embed_workflow": False,
    "save_workflow_json": False,
    "sanitize": True,
    "positive_node_id": -1,
    "negative_node_id": -1,
    "sampler_node_id": -1,
    "seed_override": -1,
    "steps_override": -1,
    "model_node_id": -1,
    "lora_node_id": -1,
    "lora_override": "",
}

_FORMAT_OPTIONS = ("不保存", "JPEG", "WEBP")
_LORA_TAG_RE = re.compile(r"\s*<lora:[^>]*>")
_LORA_HASH_RE = re.compile(r',\s*Lora hashes:\s*"[^"]*"')

# 保存操作串行锁：一键保存（路由线程）与自动保存（执行线程）共用，避免并发双击写出两份
# 或重复记账。保存本身是低频磁盘操作，全局短锁足够且不会让锁表无限增长。
_SAVE_LOCK = threading.Lock()

# 占位符展开后的文件名清洗（Windows 非法字符 / 控制字符 / 长度与层级限制）
_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_NAME_SEG_MAX = 80
_PATH_DEPTH_MAX = 4
_PREFIX_MAX = 150


# ---------------------------------------------------------------------------
# 请求参数归一化 / 前缀安全校验
# ---------------------------------------------------------------------------

def _to_bool(v, default=False):
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(v, (int, float)):
        return bool(v)
    return default


def _to_int(v, default):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _norm_int(v, default=-1, lo=-1, hi=(1 << 63) - 1):
    return max(lo, min(_to_int(v, default), hi))


def _norm_quality(v):
    return max(1, min(100, _to_int(v, _DEFAULTS["quality"])))


def _norm_extra(v):
    """格式 → "JPEG"/"WEBP"/None（None = 不保存附带格式）。"""
    s = str(v or "").strip().upper()
    if s == "JPEG":
        return "JPEG"
    if s == "WEBP":
        return "WEBP"
    return None


def _norm_mode(v):
    return "原生 ComfyUI" if str(v or "").startswith("原生") else "CivitAI 元数据"


def _valid_prefix(p):
    """前缀安全校验：空串合法（原生根目录命名）；禁止绝对路径/盘符/UNC/`..` 段。
    返回清洗后的前缀；空串表示空前缀；非法返回 None。核心 get_save_image_path 还有
    is_within_directory 兜底，这里只是不给它送坏输入。"""
    if not isinstance(p, str):
        return None
    s = p.strip()
    if not s:
        return ""
    if len(s) > 200:
        return None
    if os.path.isabs(s) or s.startswith(("\\", "/")):
        return None
    if len(s) >= 2 and s[1] == ":":
        return None
    if any(seg == ".." for seg in s.replace("\\", "/").split("/")):
        return None
    return s


def sanitize_prefix_path(prefix):
    """占位符展开后的前缀清洗（一键保存与自动保存共用）：
    - Windows 非法字符 `<>:"/\\|?*` 与控制字符替换为 `-`；
    - 每段去首尾空格与点（Windows 会静默吞掉结尾点/空格）；
    - 单段 ≤80 字符、子目录 ≤4 层、整体前缀 ≤150 字符，避免超长路径落盘失败；
    - 清洗后为空 → 返回空串（空前缀合法：落 output 根目录，由核心计数生成 `_00001_` 命名）。
    `%batch_num%` 的 `%` 不属非法字符，保留给后续替换。
    """
    segs = []
    for seg in str(prefix or "").replace("\\", "/").split("/"):
        seg = _BAD_NAME_CHARS.sub("-", seg)
        seg = seg.strip().strip(".").strip()
        if not seg:
            continue
        seg = seg[:_NAME_SEG_MAX].strip().strip(".").strip()
        if not seg:
            continue
        segs.append(seg)
        if len(segs) >= _PATH_DEPTH_MAX:
            break
    out = "/".join(segs)[:_PREFIX_MAX].rstrip(" .")
    if not out or out.endswith("/"):
        return ""
    return out


def _norm_prefix(v):
    """前缀归一化：空串/缺省 = 空前缀（合法，落 output 根目录）；非法路径返回 None 由调用方拒绝。"""
    if not isinstance(v, str):
        v = "" if v is None else str(v)
    return _valid_prefix(v)


def normalize_cfg(data):
    """一键保存请求 → 内部配置。缺省 prefix 用默认值 ComfyUI；空串仍是合法的空前缀；
    prefix=None 表示非法路径。"""
    d = data if isinstance(data, dict) else {}
    return {
        "prefix": _norm_prefix(d["prefix"]) if "prefix" in d else DEFAULT_PREFIX,
        "save_png": _to_bool(d.get("save_png"), _DEFAULTS["save_png"]),
        "extra": _norm_extra(d.get("extra_format", _DEFAULTS["extra_format"])),
        "quality": _norm_quality(d.get("quality", _DEFAULTS["quality"])),
        "mode": _norm_mode(d.get("mode", _DEFAULTS["mode"])),
        "embed_parameters": _to_bool(d.get("embed_parameters"), _DEFAULTS["embed_parameters"]),
        "embed_lora": _to_bool(d.get("embed_lora"), _DEFAULTS["embed_lora"]),
        "embed_workflow": _to_bool(d.get("embed_workflow"), _DEFAULTS["embed_workflow"]),
        "save_workflow_json": _to_bool(d.get("save_workflow_json"), _DEFAULTS["save_workflow_json"]),
        "sanitize": _to_bool(d.get("sanitize"), _DEFAULTS["sanitize"]),
        "positive_node_id": _norm_int(d.get("positive_node_id")),
        "negative_node_id": _norm_int(d.get("negative_node_id")),
        "sampler_node_id": _norm_int(d.get("sampler_node_id")),
        "seed_override": _norm_int(d.get("seed_override")),
        "steps_override": _norm_int(d.get("steps_override")),
        "model_node_id": _norm_int(d.get("model_node_id"), hi=999999999),
        "lora_node_id": _norm_int(d.get("lora_node_id"), hi=999999999),
        "lora_override": str(d.get("lora_override") or "")[:4000],
    }


# ---------------------------------------------------------------------------
# 一键保存：从缓存 _f 读像素 + 元数据 → 按节点配置写 output
# ---------------------------------------------------------------------------

def _read_full_png(path):
    """读全分辨率 PNG：返回 (PIL 像素, parameters tEXt, prompt JSON, 其它 tEXt 键)。
    with 块内 copy 出像素与文本，块关闭后仍可用。"""
    with Image.open(path) as im:
        im.load()
        pil = im.copy()
        text = dict(getattr(im, "text", None) or {})
    parameters = text.pop("parameters", "") or ""
    prompt = None
    extra = {}
    for k, v in text.items():
        try:
            obj = json.loads(v)
        except Exception:
            obj = v
        if k == "prompt":
            prompt = obj
        else:
            extra[k] = obj
    return pil, parameters, prompt, extra


def _info_for_prefix(group, cfg, prompt, width, height):
    """构造占位符展开用的 info：优先该图自己的 pi 快照（不拿当前工作流顶替），
    旧组没有快照才回退用 _f 内嵌 prompt 图静态追溯（with_hash=False，不重算模型哈希）。"""
    snap = group.get("pi")
    if isinstance(snap, dict) and snap:
        info = dict(snap)
        info["width"] = width
        info["height"] = height
        info["loras"] = []
        info["model_hash"] = None
    else:
        info = _extract_info(
            prompt, group.get("uid") or None, width, height, with_hash=False,
            sampler_override=(cfg["sampler_node_id"] if cfg["sampler_node_id"] >= 0 else None),
            model_start=(str(cfg["model_node_id"]) if cfg["model_node_id"] >= 0 else None),
            lora_start=(str(cfg["lora_node_id"]) if cfg["lora_node_id"] >= 0 else None),
        )
        if isinstance(prompt, dict):
            for nid, field in ((cfg["positive_node_id"], "positive"),
                               (cfg["negative_node_id"], "negative")):
                if nid >= 0 and str(nid) in prompt:
                    grabbed = _resolve_text(prompt, str(nid))
                    if grabbed:
                        info[field] = grabbed
        info["loras"] = []
    # 手动覆盖优先级最高（与保存节点一致）
    if cfg["seed_override"] >= 0:
        info["seed"] = cfg["seed_override"]
    if cfg["steps_override"] > 0:
        info["steps"] = cfg["steps_override"]
    if cfg["lora_override"].strip():
        info["loras"] = []  # 占位符不使用 LoRA；参数串以 _f 快照为准
    return info


def _strip_lora_params(text):
    """从既有参数串里剥掉 LoRA 内联标签与 Lora hashes 字段（embed_lora=关）。"""
    return _LORA_HASH_RE.sub("", _LORA_TAG_RE.sub("", text or ""))


def _params_for_save(raw_params, info, cfg):
    """最终写入文件的参数串：优先用 _f 里当时的权威快照，缺失才重建。"""
    params = raw_params or build_parameters(info)
    if not cfg["embed_lora"]:
        params = _strip_lora_params(params)
    if cfg["sanitize"]:
        params = _sanitize_text(params)
    return params


def _next_native_counter(folder):
    """空前缀的文件名是 `_00001_.png` 形式；核心对空串会 normpath 成 "."（得到 "._00001_"），
    所以这里按同样的 5 位计数规则自行扫描 output 根目录，保证不覆盖已有文件。"""
    best = 0
    try:
        names = os.listdir(folder)
    except OSError:
        return 1
    for name in names:
        if not name.startswith("_"):
            continue
        digits = name[1:].split("_")[0]
        if digits.isdigit():
            best = max(best, int(digits))
    return best + 1


def _resolve_save_path(prefix, output_dir, width, height):
    """统一取保存路径：空前缀落 output 根目录并按 `_00001_` 原生命名；
    非空前缀完全交给核心 get_save_image_path（子目录/占位符/计数/越界防护）。"""
    if not prefix:
        return output_dir, "", _next_native_counter(output_dir), "", ""
    return folder_paths.get_save_image_path(prefix, output_dir, width, height)


def save_cached_gid(gid, data):
    """一键保存：把缓存组 gid 的全分辨率原图按 data（节点当前 widget 值）写进 output。

    返回 dict：{ok, already?, files, px, prefix} 或 {ok: False, error}。
    error ∈ invalid_gid / invalid_prefix / no_format / full_missing。
    整个「判重 → 读取 → 写盘 → 记账」在同一把短锁内完成，并发双击只会写一份。
    """
    cfg = normalize_cfg(data)
    if cfg["prefix"] is None:
        return {"ok": False, "error": "invalid_prefix"}
    with _SAVE_LOCK:
        return _save_cached_gid_locked(gid, cfg)


def _save_cached_gid_locked(gid, cfg):
    group = group_info(gid)
    if not group:
        return {"ok": False, "error": "invalid_gid"}
    px = group.get("px")
    # 全局判重：同一像素已落盘过 → 不重复写，直接回已保存路径（即使 _f 已被清理）
    if px and is_saved(px):
        return {"ok": True, "already": True, "files": saved_files(px), "px": px}
    path = group_file(gid, "full")
    if not path:
        return {"ok": False, "error": "full_missing", "px": px}
    if not cfg["save_png"] and cfg["extra"] is None:
        return {"ok": False, "error": "no_format"}

    pil, raw_params, meta_prompt, meta_extra = _read_full_png(path)
    if pil.mode not in ("RGB", "RGBA"):
        pil = pil.convert("RGB")
    width, height = pil.size
    info = _info_for_prefix(group, cfg, meta_prompt, width, height)
    # 占位符展开后再清洗非法字符/长度/层级，确保落盘可用
    prefix = sanitize_prefix_path(_apply_filename_placeholders(cfg["prefix"], info))
    output_dir = folder_paths.get_output_directory()
    folder, filename, counter, _subfolder, _ = _resolve_save_path(
        prefix, output_dir, width, height)
    # 一键保存没有批次上下文：%batch_num% 按 0 处理（tooltip 已说明）
    base = filename.replace("%batch_num%", "0") + f"_{counter:05}_"

    write_meta = not args.disable_metadata
    native = cfg["mode"].startswith("原生")
    write_params = write_meta and cfg["embed_parameters"] and not native
    write_workflow = write_meta and (native or cfg["embed_workflow"])
    params = _params_for_save(raw_params, info, cfg)
    if cfg["sanitize"] and (write_workflow or cfg["save_workflow_json"]):
        if meta_prompt is not None:
            meta_prompt = _sanitize_obj(meta_prompt)
        if meta_extra:
            meta_extra = _sanitize_obj(meta_extra)

    arr = np.asarray(pil, dtype=np.uint8)
    if not px:
        # 老索引组没有 px：用同一量化口径补算，使判重/清理同样生效
        try:
            px = pixel_hash_u8(arr)
        except Exception:
            px = None
    files = write_image_files(
        arr, pil, folder, base,
        save_png=cfg["save_png"], extra=cfg["extra"], quality=cfg["quality"],
        write_params=write_params, params=params,
        write_workflow=write_workflow, meta_prompt=meta_prompt,
        meta_pnginfo=meta_extra, save_workflow_json=cfg["save_workflow_json"],
        extra_pnginfo=meta_extra if meta_extra else None,
    )
    rel = [os.path.relpath(os.path.join(folder, f), output_dir).replace("\\", "/")
           for f in files]
    if rel and px:
        mark_saved(px, rel, gid)
        # 保存成功后清理缓存侧原图（失败只告警，不回滚已保存记录；启动/下次执行会补删）
        try:
            drop_full_by_px(px, gid)
        except Exception as e:
            print(f"[ImageCacheSave] 警告：保存后清理缓存原图失败（已保存记录保留）：{e}")
    return {"ok": True, "already": False, "files": rel, "px": px, "prefix": prefix}


# ---------------------------------------------------------------------------
# 执行期自动保存（save_to_disk=True）
# ---------------------------------------------------------------------------

def _auto_save_batch(images, per_image, expanded_prefix, *,
                     save_png, extra, quality, write_params, params,
                     write_workflow, meta_prompt, meta_extra, save_workflow_json):
    """逐张自动落盘；同名计数走 get_save_image_path，已保存像素直接跳过。"""
    output_dir = folder_paths.get_output_directory()
    width, height = int(images[0].shape[1]), int(images[0].shape[0])
    folder, filename, counter, _subfolder, _ = _resolve_save_path(
        expanded_prefix, output_dir, width, height)
    extra_pnginfo = meta_extra if meta_extra else None
    written = []
    for batch_number, image in enumerate(images):
        gid, px = per_image[batch_number] if batch_number < len(per_image) else (None, None)
        arr = np.clip(255.0 * image.cpu().numpy(), 0, 255).astype(np.uint8)
        img = Image.fromarray(arr)
        if not px:
            try:
                px = pixel_hash_u8(arr)
            except Exception:
                px = None
        base = filename.replace("%batch_num%", str(batch_number)) + f"_{counter:05}_"
        # 与一键保存共用同一把短锁：检查账目 → 写盘 → 记账 原子化
        with _SAVE_LOCK:
            skipped = bool(px) and is_saved(px)
            if not skipped:
                files = write_image_files(
                    arr, img, folder, base,
                    save_png=save_png, extra=extra, quality=quality,
                    write_params=write_params, params=params,
                    write_workflow=write_workflow, meta_prompt=meta_prompt,
                    meta_pnginfo=meta_extra, save_workflow_json=save_workflow_json,
                    extra_pnginfo=extra_pnginfo,
                )
                if files and px:
                    rel = [os.path.relpath(os.path.join(folder, f), output_dir).replace("\\", "/")
                           for f in files]
                    mark_saved(px, rel, gid or "")
                    try:
                        drop_full_by_px(px, gid)
                    except Exception as e:
                        print(f"[ImageCacheSave] 警告：保存后清理缓存原图失败（已保存记录保留）：{e}")
                    written.extend(rel)
        if skipped:
            print(f"[ImageCacheSave] 跳过已保存：px={px[:10]}…（不重复占盘）")
        counter += 1
    return written


# ---------------------------------------------------------------------------
# 节点本体
# ---------------------------------------------------------------------------

class ImageCacheSave(io.ComfyNode):
    """图像缓存预览 + 保存：默认只预览；一键/自动保存到 output，按像素判重。"""

    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="0DAYE_ImageCacheSave",
            display_name="Image Cache Preview & Save",
            category="0DAYE",
            search_aliases=["image cache save", "preview save", "cache", "save image",
                            "缓存预览保存", "预览并保存", "一键保存"],
            description=(
                "图像缓存预览 + 保存：每张流经的图自动留档（抽屉式历史，可翻页回看）；"
                "默认不写 output。面板大图右上角「保存这张」/ 右键「保存到输出目录」"
                "可按本节点配置（前缀子目录 + 占位符、格式、画质、元数据/工作流嵌入、脱敏）"
                "单独保存当前图；打开 save_to_disk 则执行时逐张自动保存。"
                "同一像素只落盘一次（跨节点全局判重），保存成功后清理缓存侧全分辨率原图。"
            ),
            inputs=[
                io.Image.Input(
                    "images",
                    tooltip="待预览/保存的图像（支持批次）；逐张进入缓存，按需落盘",
                ),
                io.String.Input(
                    "filename_prefix",
                    default=DEFAULT_PREFIX,
                    tooltip=(
                        "文件名前缀，默认 ComfyUI（与官方 SaveImage 一致，直接写 output 根目录，"
                        "如 ComfyUI_00001_.png，不建子目录）；留空同样落根目录、按 _00001_.png 命名；"
                        "可含子目录；支持官方 "
                        "%date:yyyy-MM-dd%、%batch_num%，"
                        "本节点另支持 %seed% %steps% %cfg% %sampler% %scheduler% %denoise% "
                        "%model% %width% %height% %prompt%，以及 %model20% 这类百分比截断。"
                        "一键保存按该图自己的元数据快照展开占位符，%batch_num% 按 0 处理；"
                        "展开值会自动清洗 Windows 非法字符、去首尾空格/点，并限制单段与总长度、子目录层级；"
                        "同名计数由核心自动递增，不会覆盖已有文件"
                    ),
                ),
                io.Boolean.Input(
                    "save_to_disk", default=False,
                    label_on="自动保存", label_off="仅预览",
                    tooltip="总开关：关（默认）=执行时只写缓存预览；开=执行时把每张图按下面的保存设置写入 output（同一像素只写一次）",
                ),
                io.Boolean.Input(
                    "save_png", default=True, label_on="保存", label_off="不存",
                    tooltip="主格式 PNG（无损；唯一可内嵌完整 ComfyUI 工作流的格式）",
                ),
                io.Combo.Input(
                    "extra_format", options=list(_FORMAT_OPTIONS), default="JPEG",
                    tooltip="附带格式：在 PNG 之外再同存一张（一次最多两种格式）。JPEG/WEBP 经 EXIF UserComment 写参数串，CivitAI 可读",
                ),
                io.Int.Input(
                    "quality", default=85, min=1, max=100, advanced=True,
                    tooltip="JPEG/WEBP 画质（1–100，PNG 无损不受影响）：超高质量 95、高质量 85、一般质量 78，也可输入任意数值",
                ),
                io.Combo.Input(
                    "mode", options=["CivitAI 元数据", "原生 ComfyUI"],
                    default="CivitAI 元数据",
                    tooltip="CivitAI 元数据：写 A1111 参数串（可被 CivitAI 识别）；原生 ComfyUI：与官方 Save Image 完全一致——PNG 只嵌工作流 JSON、不写参数串",
                ),
                io.Boolean.Input(
                    "embed_parameters", default=True, label_on="嵌入", label_off="不嵌",
                    advanced=True,
                    tooltip="内嵌 CivitAI/A1111 生成参数串（PNG 的 parameters 块 / JPEG·WEBP 的 EXIF UserComment）；原生模式下无效",
                ),
                io.Boolean.Input(
                    "embed_lora", default=True, label_on="嵌入", label_off="不嵌",
                    advanced=True,
                    tooltip="参数串中附带 LoRA 信息（<lora:名:权重> 内联标签 + Lora hashes 字段）；原生模式下无效",
                ),
                io.Boolean.Input(
                    "embed_workflow", default=False, label_on="嵌入", label_off="不嵌",
                    advanced=True,
                    tooltip="PNG 额外内嵌 ComfyUI 工作流 JSON（可拖回恢复，文件明显变大，默认关）；仅对 PNG 生效；原生模式下强制嵌入",
                ),
                io.Boolean.Input(
                    "save_workflow_json", default=False, label_on="保存", label_off="不存",
                    advanced=True,
                    tooltip="额外保存一份独立的工作流 JSON 文件（与图片同名，.json 扩展名，UI 格式可拖回恢复）；默认关",
                ),
                io.Boolean.Input(
                    "sanitize", default=True, label_on="脱敏", label_off="不脱敏",
                    advanced=True,
                    tooltip="保存前脱敏：API key/token/密码等敏感控件值与常见令牌格式打码为 [REDACTED]，防止随元数据外泄",
                ),
                io.Int.Input(
                    "positive_node_id", default=-1, min=-1, max=999999, advanced=True,
                    tooltip="兜底正面提示词抓取：-1=自动追溯；填节点 ID 则直接从该节点的文本控件抓取（抓取为空时回落自动结果）。优先级低于 positive_text 接线",
                ),
                io.Int.Input(
                    "negative_node_id", default=-1, min=-1, max=999999, advanced=True,
                    tooltip="兜底负面提示词抓取：-1=自动追溯；填节点 ID 则直接从该节点的文本控件抓取（抓取为空时回落自动结果）。优先级低于 negative_text 接线",
                ),
                io.Int.Input(
                    "sampler_node_id", default=-1, min=-1, max=999999, advanced=True,
                    tooltip="兜底采样参数抓取：-1=自动追溯；填节点 ID 则把该节点当采样器解析——seed/steps/cfg/采样器/调度器与模型、LoRA 全部从它派生（解析不到时回落自动结果）",
                ),
                io.Int.Input(
                    "seed_override", default=-1, min=-1, max=(1 << 63) - 1, advanced=True,
                    tooltip="手动指定 seed（-1=不覆盖）。优先级最高，覆盖自动追溯与 sampler_node_id 的结果",
                ),
                io.Int.Input(
                    "steps_override", default=-1, min=-1, max=1000000, advanced=True,
                    tooltip="手动指定步数（-1=不覆盖）。优先级最高",
                ),
                io.Int.Input(
                    "model_node_id", default=-1, min=-1, max=999999999, advanced=True,
                    tooltip="模型/LoRA 兜底：-1=沿采样器 model 链自动追溯；填节点 ID（如 rgthree Power Lora Loader、Checkpoint 加载器）则从该节点起扫模型与 LoRA 并沿其 model 链上溯。优先级低于 lora_override",
                ),
                io.Int.Input(
                    "lora_node_id", default=-1, min=-1, max=999999999, advanced=True,
                    tooltip="LoRA 兜底（独立于模型链）：-1=跟随 model_node_id/采样器链自动追溯；填节点 ID 则额外从该节点扫 LoRA（含其 lora_stack/optional_lora_stack 链接）。优先级低于 lora_override",
                ),
                io.String.Input(
                    "lora_override", default="", multiline=True, socketless=True,
                    advanced=True,
                    tooltip="手动指定 LoRA 列表（留空=不覆盖）。每行一项，支持「名称:权重」或「<lora:名称:权重>」，省略权重记 1.0。优先级最高",
                ),
                io.String.Input(
                    "positive_text", optional=True, force_input=True,
                    tooltip="手动指定正面提示词（STRING 线）。接 LLM/文本缓存等动态文本链时用它，优先级高于自动提取",
                ),
                io.String.Input(
                    "negative_text", optional=True, force_input=True,
                    tooltip="手动指定负面提示词（STRING 线），优先级高于自动提取",
                ),
                io.Int.Input(
                    "history_key", default=-1, min=-1, max=999999, advanced=True,
                    tooltip=(
                        "-1=自动：前端在节点创建时写入当前节点实例编号，每个节点历史互相独立；"
                        "填相同数字则多个节点共享同一份历史"
                    ),
                ),
                io.Int.Input(
                    "history_max", default=DEFAULT_HISTORY_MAX, min=1,
                    max=MAX_HISTORY_MAX, step=1, advanced=True,
                    tooltip=(
                        "本节点历史最多保留多少张（默认 100，范围 1–300）。超出后最旧的只从"
                        "本节点列表移除，缓存文件由全局图片池（默认 600 组）自动淘汰"
                    ),
                ),
                io.Boolean.Input(
                    "store_full_image", default=True, advanced=True,
                    tooltip=(
                        "完整模式（默认开）：每组多存一份全分辨率 PNG 到 user/0DAYE 永久保留，"
                        "重启后仍可「保存这张」；关闭=轻量模式：原图改存 ComfyUI temp（重启清空），"
                        "一键保存仅在当次会话有效"
                    ),
                ),
            ],
            outputs=[
                io.Image.Output(
                    "images", display_name="images",
                    tooltip="原样透传输入图（原始分辨率，不受缓存缩图影响）",
                ),
                io.String.Output(
                    "parameters", display_name="parameters",
                    tooltip="实际写入图片的 A1111/CivitAI 参数串，可接预览节点查看",
                ),
            ],
            hidden=[io.Hidden.unique_id, io.Hidden.prompt, io.Hidden.extra_pnginfo],
            is_output_node=True,
        )

    @classmethod
    def execute(cls, images, filename_prefix=DEFAULT_PREFIX, save_to_disk=False,
                save_png=True, extra_format="JPEG", quality=85,
                mode="CivitAI 元数据",
                embed_parameters=True, embed_lora=True, embed_workflow=False,
                save_workflow_json=False, sanitize=True,
                positive_node_id=-1, negative_node_id=-1, sampler_node_id=-1,
                seed_override=-1, steps_override=-1,
                model_node_id=-1, lora_node_id=-1, lora_override="",
                positive_text=None, negative_text=None,
                history_key=-1, store_full_image=True,
                history_max=DEFAULT_HISTORY_MAX):
        hidden = getattr(cls, "hidden", None)
        prompt = getattr(hidden, "prompt", None)
        extra_pnginfo = getattr(hidden, "extra_pnginfo", None)
        unique_id = getattr(hidden, "unique_id", None)

        native = str(mode).startswith("原生")
        write_meta = not args.disable_metadata

        # 下次执行补删：上次保存成功但 _f 删除失败的组，按已保存账再清一次（只动已保存项）
        try:
            retry_saved_full_cleanup()
        except Exception as e:
            print(f"[ImageCacheSave] 警告：补删已保存缓存原图失败（不影响执行）：{e}")

        info = _extract_info(
            prompt, unique_id,
            int(images[0].shape[1]), int(images[0].shape[0]),
            with_hash=write_meta,
            sampler_override=(sampler_node_id if isinstance(sampler_node_id, int) and sampler_node_id >= 0 else None),
            model_start=(str(model_node_id) if isinstance(model_node_id, int) and model_node_id >= 0 else None),
            lora_start=(str(lora_node_id) if isinstance(lora_node_id, int) and lora_node_id >= 0 else None),
        )
        # 提示词覆盖（节点 ID 兜底 → 手动接线最高）：参数串与 %prompt% 占位符共用最终结果
        if isinstance(prompt, dict):
            for nid, field in ((positive_node_id, "positive"), (negative_node_id, "negative")):
                if isinstance(nid, int) and nid >= 0 and str(nid) in prompt:
                    grabbed = _resolve_text(prompt, str(nid))
                    if grabbed:
                        info[field] = grabbed
        if isinstance(positive_text, str) and positive_text.strip():
            info["positive"] = positive_text
        if isinstance(negative_text, str) and negative_text.strip():
            info["negative"] = negative_text
        if isinstance(seed_override, int) and seed_override >= 0:
            info["seed"] = seed_override
        if isinstance(steps_override, int) and steps_override > 0:
            info["steps"] = steps_override
        if isinstance(lora_override, str) and lora_override.strip():
            info["loras"] = _parse_lora_override(lora_override, with_hash=write_meta)

        raw_prefix = filename_prefix if isinstance(filename_prefix, str) else ""
        # 占位符展开后统一清洗非法字符/长度/层级（一键保存同一规则）
        expanded_prefix = sanitize_prefix_path(_apply_filename_placeholders(filename_prefix, info))

        params = ""
        if write_meta:
            if not embed_lora:
                info["loras"] = []
            params = build_parameters(info)
            if sanitize:
                params = _sanitize_text(params)

        write_params = write_meta and embed_parameters and not native
        write_workflow = write_meta and (native or embed_workflow)
        meta_prompt, meta_extra = prompt, extra_pnginfo
        if sanitize and (write_workflow or save_workflow_json):
            if prompt is not None:
                meta_prompt = _sanitize_obj(prompt)
            if extra_pnginfo:
                meta_extra = _sanitize_obj(extra_pnginfo)
        # 缓存侧内嵌的 prompt/workflow/参数串同样走脱敏，避免面板右键下载原图泄漏密钥
        cache_prompt = _sanitize_obj(prompt) if (sanitize and prompt is not None) else prompt
        cache_extra = _sanitize_obj(extra_pnginfo) if (sanitize and extra_pnginfo) else extra_pnginfo
        # 占位符快照只存正面提示词首行 50 字：同样先脱敏，不把密钥写进索引
        snap_info = info
        if sanitize:
            snap_info = dict(info)
            snap_info["positive"] = _sanitize_text(str(info.get("positive") or ""))

        per_image, _items = cache_image_batch(
            images, history_key, history_max, store_full_image,
            cache_prompt, cache_extra, params,
            save_info=snap_info,
            owner_id=(str(unique_id) if unique_id is not None else None),
        )

        extra = _norm_extra(extra_format)
        if save_to_disk:
            if not save_png and extra is None:
                print("[ImageCacheSave] 警告：save_png 关 且 附带格式=不保存，跳过自动保存")
            else:
                _auto_save_batch(
                    images, per_image, expanded_prefix,
                    save_png=bool(save_png), extra=extra,
                    quality=_norm_quality(quality),
                    write_params=write_params, params=params,
                    write_workflow=write_workflow,
                    meta_prompt=meta_prompt, meta_extra=meta_extra,
                    save_workflow_json=bool(save_workflow_json),
                )
        # 自动保存可能刚清掉 _f / 写入已保存账 → 重新取一次面板清单（f/sv 才是最新）
        items = drawer_items(history_key)
        return io.NodeOutput(images, params,
                             ui={"items": items, "filename_prefix": [raw_prefix]})
