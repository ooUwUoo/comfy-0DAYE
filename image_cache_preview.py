# -*- coding: utf-8 -*-
"""
图像缓存预览节点（ImageCachePreview）—— comfy_0DAYE

用途：
  在原生预览节点基础上增加历史缓存：每张流经本节点的图自动留档，节点内大图下方
  一行缩略图可回看，点缩略图切大图，支持翻页/上一张/下一张/清空，新图默认显示最新。
  image 输出端口原样透传（原始分辨率），可插在采样器与保存节点之间的链路任意位置。

两级容量（关键设计，勿改坏）：
  ① 抽屉层（drawers）：每个 history_key 一份索引，默认最多 DEFAULT_HISTORY_MAX(100) 条，只存 gid
     与尺寸等轻量信息（节点高级参数 history_max 可调，范围 1–300）——多个节点/多个工作流
     各自独立，索引总和再大也只占几十 KB。
  ② 文件池层（groups）：全部节点的图片文件统一放在 user/0DAYE/image_cache/，
     全局硬顶 POOL_MAX（默认 600 组，可用环境变量 0DAYE_IMAGE_CACHE_POOL_MAX 覆盖，
     下限 100；每组 = 一张大图 + 一张小图），超出按 LRU 淘汰最旧的
     并自动从所有抽屉索引里摘除该 gid。
  两层解耦的意义：无论用户建多少个预览节点、存多少个工作流，磁盘占用都由 POOL_MAX 组
  封顶，不会随节点数乘法膨胀（曾评估过「每节点 N 张」方案：20 工作流 × 5 节点 = 5000 张大图，不可接受）。
  截断口径（2026-12-16 用户确认）：只在写入（execute）时按节点 history_max 截断；
  加载索引只做 MAX_HISTORY_MAX 硬顶兜底——history_max 是 workflow 里的 widget 值，
  索引里只存 gid，加载期无从得知也不会去猜，避免无声丢历史。

  抽屉被清空/裁剪只影响索引，不删文件（文件是全局池共用资源，可能还被别的抽屉引用），
  文件只在池超限淘汰时删除。

存储（均在 user/0DAYE/，插件更新/重装/重启都不丢）：
  image_cache/{gid}_p.{png|jpg}  大图，长边 > PREVIEW_MAX_SIDE 时等比缩小（节点内显示用）；
                                 嵌 CivitAI/A1111 参数串（JPG→EXIF UserComment，PNG→tEXt
                                 parameters 块），轻量模式下右键保存的就是它，C 站照样可读
  image_cache/{gid}_t.{png|jpg}  小图，长边 > THUMB_MAX_SIDE 时等比缩小（缩略图条用；不嵌元数据）
  image_cache/{gid}_f.png        全分辨率 PNG，内嵌 prompt/workflow/CivitAI 参数串
                                 （store_full_image=完整模式才存；右键「下载 PNG（浏览器另存）」用，
                                 可拖回 ComfyUI 恢复工作流，info 带 "f" 标记）
  image_cache_history.json       {"groups": {gid: {w,h,e,f?,tf?}}, "drawers": {key: [gid...]}}
  大图/小图编码按有无 alpha 分流：RGBA 存 PNG（保留透明），RGB 存 JPEG q92
  （节点内显示用，体积省 4/5）；全分辨率文件恒为 PNG（需嵌 tEXt 元数据）。
  磁盘仍由 POOL_MAX 硬顶控制；完整模式下全分辨率 PNG 是单组体积大头（用户明确要求右键存原图）。
  参数串生成复用 save_image_metadata 的 _extract_info+build_parameters
  （自动追溯上游采样器/提示词/模型/LoRA 哈希），失败仅告警不阻断缓存。

轻量模式的会话级临时原图（2026-11-03，用户批准的 temp 复用方案）：
  轻量模式（store_full_image=False）不再丢弃原图，而是把全分辨率 PNG（同样内嵌
  prompt/workflow/参数串）写到 ComfyUI 官方 temp 目录下的插件子目录
  temp/0DAYE_image_cache/{gid}_f.png，索引带 "tf" 标记。回收完全交给官方机制——
  app/assets/lifecycle.py 的 cleanup_temp_filesystem 在启动与关闭时都会 rmtree 整个
  temp 目录，无需自建 TTL/清理器。效果：任意模式下右键都能「下载 PNG / 下载 JPG（浏览器另存）」
  （JPG 由原图即时转码，EXIF UserComment 嵌参数串）；重启后临时原图被官方清空，
  tf 标记随索引校验自然消失，菜单自动降级为只存预览图。代价：重启即失效（启动也清），
  且跑图期间 temp 持续累积到关闭才释放（用户已知情接受）。

  2026-11-05 起升级为「内容寻址 + NTFS 硬链接」：轻量/完整模式的全分辨率 PNG 均经
  shared_temp_store 落盘，与 ImageCompare 共用同一份去重索引（同像素本会话内只编码
  一次）。命中时后到者在**自己的命名路径**上创建硬链接（os.link）——
  各节点文件名/目录形式不变，磁盘物理只占一份；链接失败自动回退普通写盘。
  硬链接语义下每个消费者拥有自己的目录项：淘汰/清空照常删文件（只摘本组目录项），
  被共享引用的数据随其他链接存活到 temp 官方清理才释放；完整模式的永久 _f 与对比
  节点 A 图同像素时也只占一份磁盘（temp 清空后数据由 user 链接继续持有）。
  去重键 = 纯像素哈希（2026-11-05 用户批准「方案 A」；曾用「像素 + workflow 指纹」
  实测失效——前端工作流图每轮都在变，跨运行永不命中）；参数串写文件但不参与键
  （复用文件的参数串可能是首次落盘快照）。

抽屉层同像素去重（2026-11-05，文件级去重的配套补充）：
  文件级硬链接只省磁盘，抽屉历史仍每轮新增 gid → 面板缩略图条同图堆积（用户实测
  「每跑一次节点里就重复显示一次」）。现 execute 落盘前先算像素哈希，与本抽屉已有
  条目的 info["px"] 比对：命中仅把该条目提到「最新」位（drawer[0]），不新建组、
  不新增文件目录项；同 batch 内的重复图同样去重（新组即刻注册进索引）。px 随索引
  持久化（_load_index 校验 40 位十六进制后保留）→ 跨重启仍去重。旧条目无 px 字段
  只会首跑后再重复一次，之后纳入去重；已堆积的旧重复条目用面板「清空」一次性处理。
  代价：命中复用的参数串/元数据沿用首次落盘快照（与文件级去重同一取舍）。

前端消费（web/image_cache.js）：
  execute 的 ui.items = [{gid, w, h, f?}, ...]（当前抽屉全量，最新在前）驱动面板刷新；
  条目键名用 gid 而非 id：核心 register_cached_outputs 命中执行缓存时会剥掉所有
  output 条目的 "id" 字段，导致缓存回放时前端拿不到图 id（大图/缩略图全裂）。
  图片经本文件末尾的自定义路由 /comfy_0DAYE/image_cache/view?id=&kind= 读取
  （不走官方 /view：官方只认 output/temp/input，读不到 user 目录）。
"""

import json
import os
import random
import re
import threading
import time
from io import BytesIO

import numpy as np
from PIL import Image
from PIL.PngImagePlugin import PngInfo

import folder_paths
from comfy.cli_args import args  # 新版 ComfyUI 顶层无 cli_args 模块（与 save_image_metadata 一致）
from comfy_api.latest import io

# 复用保存元数据节点的 CivitAI 参数串管线（同包模块；测试环境无包上下文时回退绝对导入）
# jpeg_exif：JPEG 的 EXIF UserComment 公共写入口（与 SaveImageMetadata/ImageCompare 同约定）
try:
    from .save_image_metadata import _extract_info, build_parameters, jpeg_exif as _jpeg_exif
except ImportError:  # pragma: no cover
    from save_image_metadata import _extract_info, build_parameters, jpeg_exif as _jpeg_exif

# 会话级「内容寻址」共享 temp 存储：与 ImageCompare 共用同一份去重索引
# （同一张图先经本节点（轻量模式）再进对比节点时，只落一份全分辨率 PNG）
# write_png：全分辨率 PNG 编码复用缓存（与 SaveImageMetadata 串联时同像素只压缩一次，
# 各自插入自己的 tEXt 元数据，互不覆盖）
try:
    from .shared_temp_store import save_shared_png, pixel_hash, write_png
except ImportError:  # pragma: no cover
    from shared_temp_store import save_shared_png, pixel_hash, write_png


def _env_int(name, default, minimum):
    """读环境变量里的正整数（非法/缺失回落 default，且不低于 minimum）。"""
    try:
        value = int(os.environ.get(name, ""))
    except (TypeError, ValueError):
        return default
    return max(minimum, value)


# 全局图片池上限（组）；超出按 LRU 淘汰最旧。默认 600，可用环境变量覆盖（下限 100）
POOL_MAX = _env_int("0DAYE_IMAGE_CACHE_POOL_MAX", 600, 100)
DEFAULT_HISTORY_MAX = 100  # 每个抽屉（节点）默认保留的条目数（节点参数 history_max 可调）
MAX_HISTORY_MAX = 300      # history_max 硬顶（也是参数 max；避免单节点配置比全局池还大）
PREVIEW_MAX_SIDE = 1024  # 大图长边上限（节点内显示足够清晰，体积可控）
THUMB_MAX_SIDE = 160     # 小图长边上限（前端缩略图显示 56px，兼顾高清屏）
JPEG_QUALITY = 92

# 用户私有数据目录：ComfyUI/user/0DAYE/（插件更新/重装不丢，也不入 git）
USER_DATA_DIR = os.path.join(folder_paths.base_path, "user", "0DAYE")
CACHE_DIR = os.path.join(USER_DATA_DIR, "image_cache")
_INDEX_FILE = os.path.join(USER_DATA_DIR, "image_cache_history.json")
# 已保存清单（output 落盘去重账）：px -> {"files": [相对 output 根的路径...], "t": 时间戳, "gid": gid}
# 只记录「已经写进 output」的图，绝不记录缓存文件本身；与索引同目录、同锁、原子写。
_SAVED_FILE = os.path.join(USER_DATA_DIR, "image_cache_saved.json")
SAVED_MAX = 5000  # 已保存账条数硬顶：超出按 t 裁剪最旧记录（只丢标记，不动 output 文件）

# 轻量模式的会话级临时原图目录：ComfyUI 官方 temp 下的插件子目录。
# 启动/关闭时官方 cleanup_temp_filesystem 会 rmtree 整个 temp（见文件头注释），回收零代码。
TEMP_CACHE_DIR = os.path.join(folder_paths.get_temp_directory(), "0DAYE_image_cache")

# gid = 毫秒时间戳 + 随机数，前端直接用来拼 URL；只允许字母数字下划线（防路径穿越）
_VALID_GID = re.compile(r"^[0-9A-Za-z_]+$")
# 组信息里的像素哈希（sha1 十六进制，40 位小写），抽屉层同图去重用
_VALID_PX = re.compile(r"^[0-9a-f]{40}$")

_LOCK = threading.RLock()


def _load_index():
    """启动时恢复索引；文件缺失/损坏/条目异常一律跳过（不影响节点运行）。
    同时校验文件是否真的存在（用户可能手动清过 image_cache 目录），缺文件的组直接丢弃。"""
    try:
        with open(_INDEX_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return {"groups": {}, "drawers": {}}
    if not isinstance(raw, dict):
        return {"groups": {}, "drawers": {}}

    groups = {}
    raw_groups = raw.get("groups")
    if isinstance(raw_groups, dict):
        for gid, info in raw_groups.items():
            if not isinstance(gid, str) or not _VALID_GID.match(gid):
                continue
            if not isinstance(info, dict):
                continue
            w, h, e = info.get("w"), info.get("h"), info.get("e")
            if not isinstance(w, int) or not isinstance(h, int) or w < 1 or h < 1:
                continue
            e = e if e in ("png", "jpg") else "jpg"
            # 大图/小图必须都在（缺一即整组丢弃，避免前端裂图）；全分辨率文件可选：
            # 轻量模式（store_full_image=False）存的组本就没有 _f，以 f 标记记录
            if not (os.path.isfile(_group_path(gid, e, "preview"))
                    and os.path.isfile(_group_path(gid, e, "thumb"))):
                continue
            groups[gid] = {"w": w, "h": h, "e": e}
            px = info.get("px")
            if isinstance(px, str) and _VALID_PX.match(px):
                groups[gid]["px"] = px  # 保留像素哈希 → 抽屉去重跨重启仍有效
            if os.path.isfile(_group_path(gid, e, "full")):
                groups[gid]["f"] = 1
            elif os.path.isfile(_temp_full_path(gid)):
                # 轻量模式的会话级原图：文件恒在 {gid}_f.png 派生路径（硬链接落地），
                # 已被官方清空（重启）则不恢复标记
                groups[gid]["tf"] = 1

    drawers = {}
    raw_drawers = raw.get("drawers")
    if isinstance(raw_drawers, dict):
        for k, arr in raw_drawers.items():
            try:
                key = int(k)
            except (TypeError, ValueError):
                continue
            if key < 0 or not isinstance(arr, list):
                continue
            # 加载只做硬顶兜底：节点上限（history_max）是 workflow 里的 widget 值，
            # 索引里没有该信息，按默认值砍会无声丢历史 → 截断只发生在写入侧（execute）
            ids = [gid for gid in arr if isinstance(gid, str) and gid in groups][:MAX_HISTORY_MAX]
            if ids:
                drawers[key] = ids

    return {"groups": groups, "drawers": drawers}


def _group_path(gid, ext, kind):
    """kind: preview=大图(_p) / thumb=小图(_t) / full=全分辨率PNG(_f，带工作流元数据，右键保存用)。"""
    suffix = {"preview": "_p", "thumb": "_t", "full": "_f"}[kind]
    ext = "png" if kind == "full" else ext  # 全分辨率文件恒为 PNG（需嵌 tEXt 元数据）
    return os.path.join(CACHE_DIR, f"{gid}{suffix}.{ext}")


def _temp_full_path(gid):
    """轻量模式的会话级临时原图默认路径（官方 temp 子目录，启动/关闭自动清空）。"""
    return os.path.join(TEMP_CACHE_DIR, f"{gid}_f.png")


# 模块级索引：启动时从磁盘恢复，每次新增/清空落盘
_INDEX = _load_index()


def _save_index():
    """原子写盘（先 tmp 后替换，防写一半损坏）；写失败仅告警，不影响执行。"""
    data = {
        "groups": {gid: info for gid, info in _INDEX["groups"].items() if info},
        "drawers": {str(k): v for k, v in _INDEX["drawers"].items() if v},
    }
    try:
        os.makedirs(USER_DATA_DIR, exist_ok=True)
        tmp = _INDEX_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _INDEX_FILE)
    except Exception as e:
        print(f"[ImageCache] 警告：索引写盘失败：{e}")


# ---------------------------------------------------------------------------
# 已保存清单（一键保存 / 自动保存共用的全局判重账）
#
# 键 = 像素哈希 px（与 groups[gid]["px"] 同一口径）；值 = 按格式分组的已写文件：
#   {"formats": {"png": [rel], "jpg": [rel], "webp": [rel]}, "t": 时间, "gid": 组号}
# 判重口径是「像素 + 格式」：同一张图可先只存 JPG、之后再补存 PNG（或反过来）。
# 旧账（{"files": [rel...]}）读入时按扩展名推断格式并一次性迁移，写回即新结构。
# 判重范围：本插件所有缓存组（旧 ImageCachePreview 与新 ImageCacheSave 共用）；
# 不追溯旧 SaveImageMetadata 写过的图（那批没有 px 记录，追溯需扫 output 逐图算哈希）。
# 账内文件被用户手删 → 查询时自动摘除该格式，允许重新保存。
# 缓存侧 _f 只在「该像素已存过 PNG」时才删（只存 JPG/WEBP 必须留着等补 PNG）；
# _p/_t 与抽屉条目保留、output 绝不动。
# ---------------------------------------------------------------------------

# 账内格式键（与文件扩展名一一对应；.json 等工作流旁路文件不入账，避免占满 5000 条）
_SAVED_FORMATS = ("png", "jpg", "webp")


def fmt_of(rel):
    """相对文件名 → 格式键（png / jpg / webp）；其它扩展名返回 None。"""
    ext = os.path.splitext(str(rel))[1].lower()
    if ext == ".png":
        return "png"
    if ext in (".jpg", ".jpeg"):
        return "jpg"
    if ext == ".webp":
        return "webp"
    return None


def _norm_saved_entry(entry):
    """账目归一化：新结构 formats{fmt:[rel]}；旧结构 files:[rel] 按扩展名推断迁移。
    非法/空条目返回 None（调用方丢弃）。"""
    if not isinstance(entry, dict):
        return None
    t = entry.get("t") if isinstance(entry.get("t"), int) else 0
    gid = entry.get("gid")
    if not isinstance(gid, str) or not _VALID_GID.match(gid):
        gid = ""
    formats = {}
    raw = entry.get("formats")
    if isinstance(raw, dict):
        for fmt, files in raw.items():
            if fmt not in _SAVED_FORMATS or not isinstance(files, list):
                continue
            # 只收相对路径（账迁移到别的安装目录仍可用；绝对路径一律丢弃）
            rel = [f for f in files if isinstance(f, str) and f and not os.path.isabs(f)][:4]
            if rel:
                formats[fmt] = rel
    files = entry.get("files")
    if isinstance(files, list):
        # 旧结构迁移（也兼容 formats 与 files 并存的中间态）
        for f in files:
            if not isinstance(f, str) or not f or os.path.isabs(f):
                continue
            fmt = fmt_of(f)
            if not fmt:
                continue
            bucket = formats.setdefault(fmt, [])
            if f not in bucket and len(bucket) < 4:
                bucket.append(f)
    if not formats:
        return None
    return {"formats": formats, "t": t, "gid": gid}


def _trim_saved(saved):
    """按时间裁剪到 SAVED_MAX 条（最旧先丢）。只影响标记，output 文件永不触碰。
    返回是否有裁剪。"""
    changed = False
    while len(saved) > SAVED_MAX:
        oldest = min(saved, key=lambda k: saved[k].get("t", 0))
        saved.pop(oldest, None)
        changed = True
    return changed


def _load_saved():
    """启动时恢复已保存清单；文件缺失/损坏/条目异常一律跳过；超上限按时间裁剪。"""
    try:
        with open(_SAVED_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return {}
    saved = raw.get("saved") if isinstance(raw, dict) else None
    if not isinstance(saved, dict):
        return {}
    out = {}
    for px, entry in saved.items():
        if not isinstance(px, str) or not _VALID_PX.match(px):
            continue
        norm = _norm_saved_entry(entry)
        if not norm:
            continue
        out[px] = norm
    _trim_saved(out)
    return out


# 模块级已保存清单：与索引同时启动恢复
_SAVED = _load_saved()


def _save_saved():
    """原子写已保存清单；写失败仅告警，不影响本次保存结果。"""
    try:
        os.makedirs(USER_DATA_DIR, exist_ok=True)
        tmp = _SAVED_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"saved": _SAVED}, f, ensure_ascii=False)
        os.replace(tmp, _SAVED_FILE)
    except Exception as e:
        print(f"[ImageCache] 警告：已保存清单写盘失败：{e}")


def _output_root():
    try:
        return folder_paths.get_output_directory()
    except Exception:
        return ""


def _live_formats(entry):
    """账目里「文件确实还在」的格式 → {fmt: [相对路径]}（只读，不改账）。"""
    root = _output_root()
    out = {}
    for fmt, files in (entry.get("formats") or {}).items():
        alive = [rel for rel in files if os.path.isfile(os.path.join(root, rel) if root else rel)]
        if alive:
            out[fmt] = alive
    return out


def _saved_abs_files(entry):
    """清单条目 → 仍然存在的 output 绝对路径列表（相对路径按当前 output 根解析）。"""
    root = _output_root()
    out = []
    for files in _live_formats(entry).values():
        for rel in files:
            out.append(os.path.join(root, rel) if root else rel)
    return out


def _flat_saved(formats):
    """{fmt:[rel]} → 按 png/jpg/webp 顺序拍平的相对路径列表（展示用）。"""
    out = []
    for fmt in _SAVED_FORMATS:
        out.extend(formats.get(fmt) or [])
    return out


def saved_formats(px):
    """px 已保存的格式 → {fmt: [相对路径]}；文件全被手删的格式自动摘除并落盘。
    调用方据此决定还要补写哪些格式（判重口径 = 像素 + 格式）。"""
    if not isinstance(px, str) or not _VALID_PX.match(px):
        return {}
    with _LOCK:
        entry = _SAVED.get(px)
        if not entry:
            return {}
        live = _live_formats(entry)
        if live != entry.get("formats"):
            if live:
                _SAVED[px] = {"formats": live, "t": entry.get("t", 0),
                              "gid": entry.get("gid", "")}
            else:
                _SAVED.pop(px, None)
            _save_saved()
        return live


def is_saved(px):
    """px 是否已落盘到 output 且至少一个格式的文件仍在。全被手删 → 摘除记录、允许重存。"""
    return bool(saved_formats(px))


def is_saved_png(px):
    """px 是否已存过 PNG —— 缓存侧 _f 的删除判据（只存 JPG/WEBP 时必须保留原图等补 PNG）。"""
    return "png" in saved_formats(px)


def saved_files(px):
    """只读：px 已保存的文件相对路径列表（按 png → jpg → webp 顺序）。"""
    return _flat_saved(saved_formats(px))


def mark_saved(px, files, gid=""):
    """记账：px 已成功写进 output。files 为相对 output 根的文件名列表。
    按扩展名合并进 formats（同一像素的不同格式各自累计，后补的格式不覆盖已有记录）；
    .json 等旁路文件不入账。px 非法或 files 为空时静默忽略（不回滚调用方已完成的写盘）。"""
    if not isinstance(px, str) or not _VALID_PX.match(px):
        return
    rel = [f for f in (files or []) if isinstance(f, str) and f and not os.path.isabs(f)]
    if not rel:
        return
    gid = gid if isinstance(gid, str) and _VALID_GID.match(gid) else ""
    with _LOCK:
        entry = _SAVED.get(px) or {"formats": {}, "t": 0, "gid": ""}
        formats = {k: list(v) for k, v in (entry.get("formats") or {}).items()}
        for f in rel:
            fmt = fmt_of(f)
            if not fmt:
                continue
            bucket = formats.setdefault(fmt, [])
            if f not in bucket and len(bucket) < 4:
                bucket.append(f)
        if not formats:
            return
        _SAVED[px] = {"formats": formats, "t": int(time.time()), "gid": gid}
        _trim_saved(_SAVED)
        _save_saved()


def _remove_full_files(gid, info):
    """删除某组的全分辨率原图（永久 _f + temp 原图）并清 f/tf 标记；_p/_t 不动。
    删除失败只告警（已保存记录不回滚）。"""
    info.pop("f", None)
    info.pop("tf", None)
    for path in (_group_path(gid, info.get("e", "jpg"), "full"), _temp_full_path(gid)):
        try:
            os.remove(path)
        except OSError as e:
            if os.path.exists(path):
                print(f"[ImageCache] 警告：缓存原图删除失败（已保存记录保留）：{path} {e}")


def drop_full_by_px(px, gid=None):
    """保存成功后清理缓存侧全分辨率原图：删除所有同像素组的 _f（完整模式永久文件与
    轻量模式 temp 原图），并把索引里的 f/tf 标记清掉；_p/_t 与抽屉条目一律保留。
    gid 非空时该组无论如何都清理（兼容没有 px 的老索引组）。
    output 已保存文件绝不触碰。删除失败只告警（调用方不得回滚已保存记录）。
    返回受影响的组数。"""
    valid_px = isinstance(px, str) and _VALID_PX.match(px)
    if not valid_px and not gid:
        return 0
    dropped = 0
    with _LOCK:
        for g, info in list(_INDEX["groups"].items()):
            if g != gid and (not valid_px or info.get("px") != px):
                continue
            _remove_full_files(g, info)
            dropped += 1
        if dropped:
            _save_index()
    return dropped


def retry_saved_full_cleanup():
    """补删：已保存账里的 px，若缓存池仍留有其 _f（上次删除失败/进程中断），再清一次。
    只处理「output 文件确实还在」的账目，未保存的原图绝不动。启动加载与整合节点执行时调用。
    返回本次清理的组数。"""
    removed = 0
    with _LOCK:
        # 按组遍历（组数 ≤ POOL_MAX），避免账目 × 组的平方级扫描
        for gid, info in list(_INDEX["groups"].items()):
            px = info.get("px")
            if not px:
                continue
            entry = _SAVED.get(px)
            # 只有「已存过 PNG」才允许删缓存原图：只存了 JPG/WEBP 时要留着等补 PNG
            if not entry or "png" not in _live_formats(entry):
                continue
            if not (info.get("f") or os.path.isfile(_temp_full_path(gid))):
                continue
            _remove_full_files(gid, info)
            removed += 1
        if removed:
            _save_index()
    return removed


def _unreferenced_candidates():
    """返回 [(gid, info)]：不被任何抽屉引用、且原图已保存或已失效的缓存组。
    「原图未保存」的组一律保留（避免误删仅有的一份原图）。调用方须持 _LOCK。"""
    referenced = set()
    for arr in _INDEX["drawers"].values():
        referenced.update(arr)
    out = []
    for gid, info in _INDEX["groups"].items():
        if gid in referenced:
            continue
        has_full = bool(info.get("f")) and os.path.isfile(
            _group_path(gid, info.get("e", "jpg"), "full"))
        if not has_full:
            has_full = os.path.isfile(_temp_full_path(gid))
        px = info.get("px")
        saved = bool(px) and bool(_SAVED.get(px)) and bool(_saved_abs_files(_SAVED[px]))
        if has_full and not saved:
            continue
        out.append((gid, dict(info)))
    return out


def count_unreferenced():
    """只读：预计可清理的缓存组数（面板确认弹窗用）。"""
    with _LOCK:
        return len(_unreferenced_candidates())


def cleanup_unreferenced():
    """清理未引用缓存：只删既不被任何抽屉引用、且原图已保存或已失效的组。
    output 已保存文件绝不触碰。返回实际清理组数。"""
    removed = 0
    with _LOCK:
        for gid, info in _unreferenced_candidates():
            ext = info.get("e", "jpg")
            for kind in ("preview", "thumb", "full"):
                try:
                    os.remove(_group_path(gid, ext, kind))
                except OSError:
                    pass
            try:
                os.remove(_temp_full_path(gid))
            except OSError:
                pass
            _INDEX["groups"].pop(gid, None)
            removed += 1
        if removed:
            _save_index()
    return removed


def group_info(gid):
    """只读：取某组的索引信息副本（不存在/非法 gid 返回 None），供一键保存读 px/pi/uid。"""
    if not isinstance(gid, str) or not _VALID_GID.match(gid):
        return None
    with _LOCK:
        info = _INDEX["groups"].get(gid)
        return dict(info) if info else None


def _norm_key(key):
    """history_key 兜底：-1/非法值归 0 号抽屉（与 TextCacheWithHistory 同一约定）。"""
    try:
        key = int(key)
    except (TypeError, ValueError):
        key = 0
    return 0 if key < 0 else key


def _norm_history_max(value):
    """history_max 兜底：非法值回落默认，再钳制到 [1, min(MAX_HISTORY_MAX, POOL_MAX)]
    （单节点上限不得超过全局池，否则池淘汰会立刻把它自己的条目摘走）。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = DEFAULT_HISTORY_MAX
    return max(1, min(n, MAX_HISTORY_MAX, POOL_MAX))


def _to_u8(t):
    """[H,W,C] float 0-1 tensor → uint8 数组（4 通道保留 alpha）。
    float() 先兜底：半精度/bfloat16 张量直接转 numpy 会出错。
    注释补充：该量化口径同时是全分辨率 PNG 编码复用缓存的内容键，勿随意改动。"""
    arr = np.clip(t.detach().float().cpu().numpy() * 255.0, 0, 255).astype(np.uint8)
    if arr.ndim == 2:
        arr = arr[..., None]
    return arr


def _pil_of_u8(arr):
    """uint8 数组 → PIL（4 通道保留 RGBA 以便透明图存 PNG，其余统一 RGB）。"""
    c = arr.shape[2]
    if c == 4:
        return Image.fromarray(arr, "RGBA")
    if c == 1:
        return Image.fromarray(arr[..., 0], "L").convert("RGB")
    return Image.fromarray(arr[..., :3], "RGB")


def _to_pil(t):
    """[H,W,C] float 0-1 tensor → PIL（4 通道保留 RGBA 以便透明图存 PNG，其余统一 RGB）。"""
    return _pil_of_u8(_to_u8(t))


def _fit(pil, max_side):
    """长边超过上限时等比缩小；未超限原样返回。
    大比例缩小时 reducing_gap 会先做多级预缩，比直接 LANCZOS 快一个量级，画质差异对预览无感。"""
    w, h = pil.size
    m = max(w, h)
    if m <= max_side:
        return pil
    s = max_side / m
    size = (max(1, round(w * s)), max(1, round(h * s)))
    return pil.resize(size, Image.LANCZOS, reducing_gap=2.0)


def _png_metadata(pnginfo, prompt, extra_pnginfo, parameters=None):
    """按官方 SaveImage 约定写 PNG tEXt：prompt + extra_pnginfo 各键（workflow 等），可拖回恢复；
    parameters 非空时附带 A1111 参数串（CivitAI 读 PNG 的读取点）。"""
    if args.disable_metadata:
        return
    if parameters:
        pnginfo.add_text("parameters", parameters)
    if prompt is not None:
        pnginfo.add_text("prompt", json.dumps(prompt))
    if extra_pnginfo is not None:
        for k, v in extra_pnginfo.items():
            pnginfo.add_text(k, json.dumps(v))


def _save_group(t, prompt=None, extra_pnginfo=None, parameters=None, store_full=True,
                store_preview=True):
    """单张图落盘为一组文件，返回 (gid, info)；失败返回 (None, None)。
    {gid}_p: 大图（≤1024，节点内显示；嵌 CivitAI 参数串——JPG 走 EXIF UserComment / PNG 走 tEXt）
    {gid}_t: 小图（≤160，缩略图条；不嵌元数据）
    {gid}_f: 全分辨率 PNG 带工作流元数据（store_full=True 存到 image_cache/ 永久保留，info 带 "f"）；
             store_full=False（轻量模式）经会话级共享存储写官方 temp（重启即清），info 带 "tf"。
             两种模式都经 shared_temp_store 内容寻址：命中时在各自命名路径上硬链接落地
             （零拷贝，磁盘只占一份；与 ImageCompare 共享同一份索引）。两者右键都能
             「下载 PNG / 下载 JPG（浏览器另存）」。
    store_preview=False（自动保存开着时）：不写 _p，只留 _t；info 带 "np"，
    大图源改由 output 里已存的那份文件提供（见 po，由 refresh_preview_output 登记）。"""
    try:
        u8 = _to_u8(t)
        pil = _pil_of_u8(u8)
        orig_w, orig_h = pil.size
        prev = _fit(pil, PREVIEW_MAX_SIDE)
        thumb = _fit(prev, THUMB_MAX_SIDE)
        ext = "png" if prev.mode == "RGBA" else "jpg"
        gid = f"{int(time.time() * 1000)}{random.randrange(10 ** 6):06d}"
        os.makedirs(CACHE_DIR, exist_ok=True)
        if ext == "png":
            if store_preview:
                pi = PngInfo()
                if not args.disable_metadata and parameters:
                    pi.add_text("parameters", parameters)
                prev.save(_group_path(gid, ext, "preview"), "PNG", pnginfo=pi)
            thumb.save(_group_path(gid, ext, "thumb"), "PNG")
        else:
            # exif 为 None（无参数串/disable_metadata）时不要传 exif 参数——
            # 部分 Pillow 版本对 exif=None 会走 len(exif) 路径直接抛 TypeError
            if store_preview:
                exif = _jpeg_exif(parameters)
                kw = {"quality": JPEG_QUALITY}
                if exif is not None:
                    kw["exif"] = exif
                prev.save(_group_path(gid, ext, "preview"), "JPEG", **kw)
            thumb.save(_group_path(gid, ext, "thumb"), "JPEG", quality=JPEG_QUALITY)
        info = {"w": orig_w, "h": orig_h, "e": ext}
        if not store_preview:
            info["np"] = 1  # 无 _p：大图源在 output（po），由 refresh_preview_output 登记
        pnginfo = PngInfo()
        _png_metadata(pnginfo, prompt, extra_pnginfo, parameters)

        def _write_full(path, _arr=u8, _pil=pil, _pi=pnginfo):
            # 经会话级编码缓存：与 SaveImageMetadata 同像素时只压缩一次，
            # 文本块（prompt/workflow/parameters）仍在本次落盘时单独插入，元数据不串味
            write_png(path, _arr, _pil, _pi)

        if store_full:
            # 完整模式：永久 _f 也经共享存储——命中时硬链接零拷贝（与对比节点 A 图
            # 同像素只占一份磁盘）；temp 链接被官方清空后数据由本 user 链接继续持有。
            save_shared_png(t, lambda: _group_path(gid, ext, "full"), _write_full)
            info["f"] = 1
        else:
            # 轻量模式：全分辨率原图写官方 temp（启动/关闭自动清空，回收零代码）。
            # 经共享存储落盘：命中时在 {gid}_f.png 派生路径上硬链接（零拷贝），
            # 未命中正常编码写盘；文件恒在派生路径 → info["tf"] 只需布尔标记。
            # 失败仅告警：预览缓存已落盘，不因此整组失败
            try:
                save_shared_png(t, lambda: _temp_full_path(gid), _write_full)
                info["tf"] = 1
            except Exception as te:
                print(f"[ImageCache] 警告：临时原图写入失败（不影响预览缓存）：{te}")
        return gid, info
    except Exception as e:
        print(f"[ImageCache] 警告：图片缓存落盘失败：{e}")
        return None, None


def store_full_for_gid(gid, t, prompt=None, extra_pnginfo=None, parameters=""):
    """给已存在的缓存组补写全分辨率原图 _f（自动保存 PNG 失败时的兜底）。
    未写全图的原图组（f/tf 皆无）在补写成功后标 f=1；已有则直接返回 True。
    与正常落盘同一条 write_png + 共享存储路径（同像素零拷贝）。失败只告警返回 False。"""
    if not isinstance(gid, str) or not _VALID_GID.match(gid):
        return False
    with _LOCK:
        info = _INDEX["groups"].get(gid)
        if not info:
            return False
        path = _group_path(gid, info.get("e", "jpg"), "full")
        if os.path.isfile(path):
            if not info.get("f"):
                info["f"] = 1
                _save_index()
            return True
    try:
        u8 = _to_u8(t)
        pil = _pil_of_u8(u8)
        pnginfo = PngInfo()
        _png_metadata(pnginfo, prompt, extra_pnginfo, parameters)
        save_shared_png(t, lambda: path,
                        lambda p: write_png(p, u8, pil, pnginfo))
    except Exception as e:
        print(f"[ImageCache] 警告：补写缓存全分辨率原图失败（不影响已保存的 output）：{e}")
        return False
    with _LOCK:
        info = _INDEX["groups"].get(gid)
        if info is not None:
            info["f"] = 1
            _save_index()
    return True


def store_preview_for_gid(gid, t, parameters=""):
    """给已存在的组补写大图 _p（自动保存没产出可读 output 文件时的兜底），并清掉 np/po
    标记（有 _p 后大图不再依赖 output）。已有 _p 直接返回 True；失败只告警返回 False。"""
    if not isinstance(gid, str) or not _VALID_GID.match(gid):
        return False
    with _LOCK:
        info = _INDEX["groups"].get(gid)
        if not info:
            return False
        ext = info.get("e", "jpg")
        path = _group_path(gid, ext, "preview")
        if os.path.isfile(path):
            if info.pop("np", None) is not None:
                info.pop("po", None)
                _save_index()
            return True
    try:
        u8 = _to_u8(t)
        pil = _pil_of_u8(u8)
        prev = _fit(pil, PREVIEW_MAX_SIDE)
        if ext == "png":
            pi = PngInfo()
            if not args.disable_metadata and parameters:
                pi.add_text("parameters", parameters)
            prev.save(path, "PNG", pnginfo=pi)
        else:
            exif = _jpeg_exif(parameters)
            kw = {"quality": JPEG_QUALITY}
            if exif is not None:
                kw["exif"] = exif
            prev.save(path, "JPEG", **kw)
    except Exception as e:
        print(f"[ImageCache] 警告：补写缓存大图失败（该条目将标记为失效）：{e}")
        return False
    with _LOCK:
        info = _INDEX["groups"].get(gid)
        if info is not None:
            info.pop("np", None)
            info.pop("po", None)
            _save_index()
    return True


def _drop_group(gid):
    """淘汰一组：删 user 目录下的永久文件（大图/小图/完整模式原图）+ temp 会话原图 +
    摘除所有抽屉里的引用。硬链接语义：删除只摘本组目录项，被 ImageCompare 等共享
    引用的数据随其链接存活，互不影响（调用方须持 _LOCK）。"""
    info = _INDEX["groups"].pop(gid, None)
    if not info:
        return
    for kind in ("preview", "thumb", "full"):
        try:
            os.remove(_group_path(gid, info.get("e", "jpg"), kind))
        except OSError:
            pass
    try:
        os.remove(_temp_full_path(gid))
    except OSError:
        pass
    for arr in _INDEX["drawers"].values():
        while gid in arr:
            arr.remove(gid)


def _prune_pool():
    """全局池超限时按插入顺序（最旧在前）淘汰（调用方须持 _LOCK）。"""
    groups = _INDEX["groups"]
    while len(groups) > POOL_MAX:
        _drop_group(next(iter(groups)))


def drawer_items(key):
    """只读：某抽屉的条目清单（最新在前），供前端面板在加载工作流/重启后恢复显示。
    条目 {gid, w, h, f?, tf?, sv?, sf?, sp?}——f=1 有永久全分辨率文件；tf=1 有会话级临时原图
    （轻量模式）；sv=1 已保存进 output，sf=已保存的格式键（png/jpg/webp），
    sp=首个已保存文件的相对路径（展示用）。
    tf 实时校验文件是否还在（temp 目录可能被系统/用户清理），不在则不下发该标记。"""
    key = _norm_key(key)
    with _LOCK:
        ids = _INDEX["drawers"].get(key) or []
        out = []
        for gid in ids:
            info = _INDEX["groups"].get(gid)
            if info:
                # 键名必须避开 "id"：ComfyUI 核心 register_cached_outputs 的 _strip_ids
                # 会在节点命中执行缓存时删掉所有 output 条目的 "id"（它以为那是资管
                # asset id），导致缓存回放时前端拿到 id=undefined、大图与缩略图全裂
                it = {"gid": gid, "w": info["w"], "h": info["h"]}
                if info.get("f"):
                    it["f"] = 1
                elif info.get("tf") and os.path.isfile(_temp_full_path(gid)):
                    it["tf"] = 1
                # 大图源全缺（无 _p、output 里那份也没了、原图也没了）→ 标记失效，
                # 前端打灰色角标并提供「清理失效条目」入口（绝不自动清理）
                if preview_source(gid, info) is None:
                    it["pv"] = 0
                px = info.get("px")
                fmts = saved_formats(px) if px else {}
                if fmts:
                    it["sv"] = 1
                    # 按格式下发（判重口径 = 像素 + 格式）：前端据此显示「已存 png/jpg」并判断可否补写
                    it["sf"] = [f for f in _SAVED_FORMATS if f in fmts]
                    files = _flat_saved(fmts)
                    if files:
                        it["sp"] = files[0]
                out.append(it)
        return out


def count_broken_previews(key):
    """某抽屉里「大图源已失效」的条目数（只统计，不清理）。dry-run 用。"""
    key = _norm_key(key)
    with _LOCK:
        ids = list(_INDEX["drawers"].get(key) or [])
        return sum(1 for g in ids
                   if preview_source(g, _INDEX["groups"].get(g) or {}) is None)


def cleanup_broken_previews(key):
    """清理某抽屉里大图源已失效的条目（用户点「清理失效条目」并确认后才调用）。
    只从该抽屉摘除；不再被任何抽屉引用的组整组淘汰（含缩略图），仍被别处引用的保留。
    绝不自动静默清理（history_max/池上限/清理未引用都不会动这些条目）。返回清理条数。"""
    key = _norm_key(key)
    removed = 0
    with _LOCK:
        ids = list(_INDEX["drawers"].get(key) or [])
        keep = []
        for g in ids:
            info = _INDEX["groups"].get(g)
            if info and preview_source(g, info) is None:
                removed += 1
                continue
            keep.append(g)
        if removed:
            _INDEX["drawers"][key] = keep
            referenced = set()
            for arr in _INDEX["drawers"].values():
                referenced.update(arr)
            for g in ids:
                if g not in keep and g not in referenced:
                    _drop_group(g)
            _save_index()
    return removed


def clear_drawer(key):
    """清空某抽屉索引（内存+磁盘同步）。不删图片文件——文件是全局池共用资源，
    可能还被别的抽屉引用，只在池超限淘汰时自然释放。返回是否有内容被清。"""
    key = _norm_key(key)
    with _LOCK:
        existed = bool(_INDEX["drawers"].get(key))
        _INDEX["drawers"].pop(key, None)
        _save_index()
        return existed


def preview_source(gid, info=None):
    """该组「大图」的可用源：_p → output 里 po 指向的已存文件 → 全分辨率 _f/_tf。
    自动保存的组没有 _p；存过任一格式的手动组 _p 也会被回收（见 reclaim_previews_by_px），
    大图就靠 output 那份文件。**已登记 po 的组不再回退 _f/_tf**：output 文件被删就如实
    返回 None（前端打失效角标、面板统计可清理条目），绝不用 _t 缩略图或 _f 顶替大图。
    都没有返回 None。"""
    if not isinstance(gid, str) or not _VALID_GID.match(gid):
        return None
    if info is None:
        with _LOCK:
            info = _INDEX["groups"].get(gid)
    if not info:
        return None
    path = _group_path(gid, info.get("e", "jpg"), "preview")
    if os.path.isfile(path):
        return path
    po = info.get("po")
    cand = saved_abs_path(po) if po else None
    if cand and os.path.isfile(cand):
        return cand
    if po or info.get("np"):
        # 已登记 po（存过任一格式后已回收 _p 的组）或 np 组（自动保存开着不写 _p）：
        # 大图源就是 output 里那份。它不在了就如实标失效——不拿 _f/_tf/_t 顶替，
        # 否则用户永远看不到“源缺失”（自动保存失败时由兜底逻辑补写 _p 并清 np）。
        return None
    full = _group_path(gid, info.get("e", "jpg"), "full")
    if os.path.isfile(full):
        return full
    if info.get("tf"):
        tmp = _temp_full_path(gid)
        if os.path.isfile(tmp):
            return tmp
    return None


def saved_source(gid, fmts=("png", "jpg", "webp")):
    """该组在 output 里已存的文件绝对路径（按 fmts 顺序优先，文件必须仍在）；无则 None。
    用于「缓存无 _f 时」的下载兜底——缓存优先、output 兜底，绝不反过来。"""
    info = group_info(gid)
    if not info:
        return None
    px = info.get("px")
    have = saved_formats(px) if px else {}
    for fmt in fmts:
        for rel in have.get(fmt) or []:
            path = saved_abs_path(rel)
            if path and os.path.isfile(path):
                return path
    return None


def reclaim_previews_by_px(px):
    """该像素已成功存过任一格式（PNG/JPG/WEBP）→ 回收同像素所有组的 _p 大图，
    只保留 _t 缩略图；索引登记 po 指向 output 里的首选文件（png → jpg → webp），
    大图/下载改读它（不重算原图）。与 drop_full_by_px 同一跨组口径；只删这些组自己的
    缓存文件，绝不碰 output。没有可用的 output 文件时直接返回 0（不误删）。
    异常只打日志，不影响已完成的保存。返回回收的组数。"""
    if not px:
        return 0
    have = saved_formats(px)  # 已按「文件确实还在」剪枝
    src_rel = None
    for fmt in ("png", "jpg", "webp"):
        for rel in have.get(fmt) or []:
            path = saved_abs_path(rel)
            if path and os.path.isfile(path):
                src_rel = rel
                break
        if src_rel:
            break
    if not src_rel:
        return 0
    touched = 0
    with _LOCK:
        gids = [g for g, info in _INDEX["groups"].items() if info.get("px") == px]
        for gid in gids:
            info = _INDEX["groups"].get(gid)
            if not info:
                continue
            info["po"] = src_rel   # 大图/下载源：output 里那份已存文件
            info.pop("p", None)    # 索引里若残留 _p 标记一并清掉
            path = _group_path(gid, info.get("e", "jpg"), "preview")
            if os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError as e:
                    print(f"[ImageCache] 警告：删除预览图失败 {gid}：{e}")
                    continue
            touched += 1
        if gids:
            _save_index()
    return touched


def refresh_preview_output(gid):
    """给「没有 _p」的组登记大图源：output 里已存的文件（png → jpg → webp 优先）。
    只在 info 带 np（只开 JPG/WEBP 自动保存）时生效；返回登记的相对路径或 None。"""
    if not isinstance(gid, str) or not _VALID_GID.match(gid):
        return None
    with _LOCK:
        info = _INDEX["groups"].get(gid)
        if not info or not info.get("np"):
            return None
        px = info.get("px")
        have = saved_formats(px) if px else {}
        rel = None
        for fmt in ("png", "jpg", "webp"):
            if have.get(fmt):
                rel = have[fmt][0]
                break
        if not rel:
            return None
        if info.get("po") != rel:
            info["po"] = rel
            _save_index()
        return rel


def group_file(gid, kind):
    """只读：取某组的文件绝对路径（不存在/非法 gid 返回 None），供 view/download/reveal 路由用。
    kind: preview（默认）/ thumb / full（全分辨率 PNG，右键保存用——完整模式取永久 _f，
    轻量模式回退取官方 temp 里的会话级临时原图）。kind=preview 且无 _p 时按
    preview_source 的顺序兜底（output 里已存文件 → _f/_tf）。"""
    if not isinstance(gid, str) or not _VALID_GID.match(gid):
        return None
    if kind not in ("preview", "thumb", "full"):
        kind = "preview"
    with _LOCK:
        info = _INDEX["groups"].get(gid)
    if not info:
        return None
    if kind == "preview":
        return preview_source(gid, info)
    path = _group_path(gid, info.get("e", "jpg"), kind)
    if os.path.isfile(path):
        return path
    if kind == "full" and info.get("tf"):
        # 轻量模式：文件恒在 {gid}_f.png 派生路径（共享存储硬链接也落在这里）
        path = _temp_full_path(gid)
        return path if os.path.isfile(path) else None
    return None


def png_to_jpg(path, quality=95):
    """把一个 PNG 文件即时转码为 JPG 字节流（不落盘）。参数串从 PNG tEXt 或 JPEG EXIF
    UserComment 取出并嵌进 EXIF UserComment（CivitAI 读取点，与保存元数据节点同约定）；
    alpha 通道随 convert("RGB") 自然丢弃（JPEG 不支持透明）。失败返回 None。"""
    try:
        with Image.open(path) as im:
            params = (getattr(im, "text", None) or {}).get("parameters") \
                or im.info.get("parameters") or ""
            pil = im.convert("RGB")  # convert 恒返回副本，with 块关闭后仍可用
        buf = BytesIO()
        exif = _jpeg_exif(params)
        kw = {"quality": quality}
        if exif is not None:
            kw["exif"] = exif
        pil.save(buf, "JPEG", **kw)
        return buf.getvalue()
    except Exception as e:
        print(f"[ImageCache] 警告：PNG 转 JPG 失败：{e}")
        return None


def full_to_jpg(gid, quality=95):
    """把某组的全分辨率 PNG（完整模式 _f 或轻量模式 temp 临时原图）即时转码为 JPG 字节流
    （不落盘、无额外缓存）。缓存优先、output 兜底：没有 _f 时才用 output 里已存的 PNG 当源
    （自动保存开时缓存侧不写 _f）。返回 bytes；图组不存在/无源/转码失败返回 None。"""
    path = group_file(gid, "full") or saved_source(gid, ("png",))
    if not path:
        return None
    return png_to_jpg(path, quality)


def _win_reveal(path):
    """Windows：资源管理器打开父目录并选中文件。返回 None=成功，否则错误字符串。

    不用 `explorer /select,"路径"` 命令行方式：subprocess 传参时该写法常被 explorer
    解析失败，只打开默认文件夹（桌面/文档），不定位目标（2026-10-26 实测）。
    改用 Shell API SHOpenFolderAndSelectItems，无解析歧义，路径含空格也可靠。"""
    import ctypes
    from ctypes import wintypes

    shell32 = ctypes.windll.shell32
    ole32 = ctypes.windll.ole32
    shell32.SHParseDisplayName.argtypes = [
        wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        wintypes.DWORD, ctypes.POINTER(wintypes.ULONG)]
    shell32.SHOpenFolderAndSelectItems.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), wintypes.DWORD]
    shell32.ILFree.argtypes = [ctypes.c_void_p]

    hr_init = ole32.CoInitialize(None)  # SHOpenFolderAndSelectItems 要求 COM 已初始化
    pidl_dir = ctypes.c_void_p()
    pidl_item = ctypes.c_void_p()
    try:
        if shell32.SHParseDisplayName(os.path.dirname(path), None,
                                      ctypes.byref(pidl_dir), 0, None) != 0:
            return "无法解析目录路径"
        if shell32.SHParseDisplayName(path, None,
                                      ctypes.byref(pidl_item), 0, None) != 0:
            return "无法解析文件路径"
        items = (ctypes.c_void_p * 1)(pidl_item)
        if shell32.SHOpenFolderAndSelectItems(pidl_dir, 1, items, 0) != 0:
            return "资源管理器定位失败"
        return None
    finally:
        if pidl_dir:
            shell32.ILFree(pidl_dir)
        if pidl_item:
            shell32.ILFree(pidl_item)
        if hr_init in (0, 1):  # S_OK / S_FALSE → 配对 CoUninitialize
            ole32.CoUninitialize()


def _reveal_path(path):
    """调起系统文件管理器并定位/选中文件。返回 None=成功，否则错误字符串。
    非 Windows：macOS 用 open -R，其它平台退化为打开所在目录。"""
    if os.name == "nt":
        err = _win_reveal(path)
        if err is None:
            return None
        # Shell API 失败 → 回退命令行（字符串形式传参，等同 Win+R 里输入的写法）
        try:
            import subprocess
            subprocess.Popen('explorer /select,"{}"'.format(path))
            return None
        except Exception as e:
            return f"{err}; {e}"
    try:
        import subprocess
        import sys
        if sys.platform == "darwin":
            subprocess.run(["open", "-R", path], timeout=10, check=True)
        else:  # Linux 等：没有通用「选中文件」，退化为打开所在目录
            subprocess.run(["xdg-open", os.path.dirname(path)], timeout=10, check=True)
    except Exception as e:
        return str(e)
    return None


def reveal_group(gid, kind):
    """在系统文件管理器中定位并选中某组缓存文件（右键菜单「打开图片路径」）。
    复用 group_file 的 gid 校验与存在性检查，路径必在缓存目录内，无穿越风险。
    返回 (ok, error_or_path)。"""
    path = group_file(gid, kind)
    if not path:
        return False, "not_found"
    err = _reveal_path(path)
    if err is not None:
        return False, err
    return True, path


def saved_abs_path(rel):
    """已保存账里的相对 output 路径 → output 内绝对路径。
    非法（绝对路径/盘符/`..`/空）或越界（不在 output 内）返回 None。"""
    if not isinstance(rel, str):
        return None
    rel = rel.strip().replace("\\", "/")
    if not rel or len(rel) > 512 or "\x00" in rel:
        return None
    if os.path.isabs(rel) or rel.startswith("/"):
        return None
    if len(rel) >= 2 and rel[1] == ":":
        return None
    parts = [seg for seg in rel.split("/") if seg]
    if not parts or any(seg == ".." for seg in parts):
        return None
    root = _output_root()
    if not root:
        return None
    try:
        root_abs = os.path.abspath(root)
        path = os.path.abspath(os.path.join(root_abs, *parts))
        if os.path.commonpath([os.path.normcase(path), os.path.normcase(root_abs)]) != \
                os.path.normcase(root_abs):
            return None
    except (OSError, ValueError):
        return None
    return path


def reveal_saved(rel, opener=None):
    """在文件管理器中定位并选中「已保存到 output」的文件（右键「查看已保存位置」）。
    返回 (ok, info)：成功 info=绝对路径；失败 info ∈ invalid_path / not_found / reveal_failed。
    opener 仅测试注入用（默认 _reveal_path），便于离线验证而不真正弹资源管理器。"""
    path = saved_abs_path(rel)
    if not path:
        return False, "invalid_path"
    if not os.path.isfile(path):
        return False, "not_found"
    err = (opener or _reveal_path)(path)
    if err is not None:
        return False, "reveal_failed"
    return True, path


_PREFIX_SNAPSHOT_KEYS = ("seed", "steps", "cfg", "sampler_name", "scheduler",
                         "denoise", "model_name", "width", "height")


def _json_scalar(v):
    """索引落 JSON 时的标量兜底：只保留 JSON 原生类型，其它（numpy 等）置 None。"""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return None


def prefix_snapshot(info):
    """从保存管线的 info 里摘出文件名占位符所需的最小快照（存进 groups[gid]["pi"]）。
    一键保存时即使原工作流已变，也能按「这张图当时的 seed/模型」展开 %seed%/%model%；
    只保留标量 + 正面提示词首行 50 字，避免索引膨胀。"""
    if not isinstance(info, dict):
        return None
    snap = {k: _json_scalar(info.get(k)) for k in _PREFIX_SNAPSHOT_KEYS}
    pos = (info.get("positive") or "").split("\n")[0].strip()
    snap["positive"] = str(pos)[:50]
    return snap


def cache_image_batch(image, key=-1, cap=DEFAULT_HISTORY_MAX, store_full=True,
                      prompt=None, extra_pnginfo=None, parameters="",
                      save_info=None, owner_id=None, store_preview=True):
    """把一批图写进缓存抽屉（供预览节点与整合节点共用）。

    行为与旧 execute 完全一致：进循环前按 cap 预截断 → 逐张查抽屉像素去重
    （命中只提到最新位、不新建组）→ 未命中才 _save_group 落盘 → 注册 + 池淘汰。
    save_info（保存管线 info）非空时，新组额外记录 pi（占位符快照）与 uid（节点 id）。
    返回 (per_image, items)：per_image[i] = (gid 或 None, px 或 None)，与批次对齐；
    items = 当前抽屉全量清单（最新在前），供 ui.items / 落盘判重使用。
    """
    key = _norm_key(key)
    cap = _norm_history_max(cap)
    n = int(image.shape[0])
    # 进循环前先按本次上限裁一次：把 history_max 调小后，即使本批全被像素去重命中
    # （下面 continue 分支不走截断）也能立刻收缩，不必等下一张新图。
    with _LOCK:
        drawer = _INDEX["drawers"].setdefault(key, [])
        if len(drawer) > cap:
            del drawer[cap:]
            _save_index()
    snap = prefix_snapshot(save_info)
    owner = None if owner_id is None else str(owner_id)
    per_image = []
    for i in range(n):
        t_i = image[i].contiguous()
        try:
            ph = pixel_hash(t_i)
        except Exception:
            ph = None
        if ph is not None:
            with _LOCK:
                drawer = _INDEX["drawers"].setdefault(key, [])
                hit = next((g for g in drawer
                            if (_INDEX["groups"].get(g) or {}).get("px") == ph), None)
                if hit is not None:
                    # 同像素已在抽屉：仅把它提到最前（=「最新」位），不新建组
                    if drawer[0] != hit:
                        drawer.remove(hit)
                        drawer.insert(0, hit)
                        _save_index()
                    per_image.append((hit, ph))
                    continue
        gid, info = _save_group(t_i, prompt, extra_pnginfo, parameters,
                                store_full=bool(store_full),
                                store_preview=bool(store_preview))
        if gid:
            if ph is not None:
                info["px"] = ph
            if snap:
                info["pi"] = snap
            if owner is not None:
                info["uid"] = owner
            with _LOCK:
                _INDEX["groups"][gid] = info
                drawer = _INDEX["drawers"].setdefault(key, [])
                drawer.insert(0, gid)
                del drawer[cap:]
                _prune_pool()
                _save_index()
        per_image.append((gid, ph))
    return per_image, drawer_items(key)


class ImageCachePreview(io.ComfyNode):
    """图像缓存预览：大图 + 历史缩略图条（翻页自适应节点宽度），image 原样透传。"""

    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="0DAYE_ImageCachePreview",
            display_name="Image Cache Preview",
            category="0DAYE",
            description=(
                "图像缓存预览：每张流经的图自动留档，大图下方缩略图条可回看翻页"
                "（页容量随节点宽度自适应），点小图切大图，可上一张/下一张/清空；"
                "同像素图不重复入档（自动复用已有条目）；"
                "image 原样透传（原始分辨率）"
            ),
            inputs=[
                io.Image.Input(
                    "image",
                    tooltip="待预览的图片；流经本节点时自动写入历史缓存，原图直通输出端口",
                ),
                io.Int.Input(
                    "history_key",
                    default=-1,
                    min=-1,
                    max=999999,
                    advanced=True,
                    tooltip=(
                        "-1=自动：前端在节点创建时写入当前节点实例编号，每个节点历史互相独立；"
                        "填相同数字则多个节点共享同一份历史"
                    ),
                ),
                io.Boolean.Input(
                    "store_full_image",
                    default=True,
                    advanced=True,
                    tooltip=(
                        "完整模式（默认开）：每组多存一份全分辨率 PNG（内嵌 prompt/workflow/"
                        "CivitAI 参数串）到 user/0DAYE 永久保留；关闭=轻量模式：原图改存 "
                        "ComfyUI temp 目录（重启自动清空），两种模式右键都能存 PNG 原图或 JPG"
                    ),
                ),
                io.Int.Input(
                    "history_max",
                    default=DEFAULT_HISTORY_MAX,
                    min=1,
                    max=MAX_HISTORY_MAX,
                    step=1,
                    advanced=True,
                    tooltip=(
                        "本节点历史最多保留多少张（默认 100，范围 1–300）。超出后最旧的只从"
                        "本节点列表移除，缓存文件由全局图片池（默认 600 组）自动淘汰"
                    ),
                ),
            ],
            outputs=[
                io.Image.Output(
                    "image",
                    display_name="image",
                    tooltip="原样透传输入图（原始分辨率，不受缓存缩图影响）",
                ),
            ],
            # 全分辨率 PNG 需嵌 prompt/workflow 元数据（右键保存可拖回恢复工作流）；
            # unique_id 供 CivitAI 参数串从本节点起精准追溯上游采样器/提示词
            hidden=[io.Hidden.prompt, io.Hidden.extra_pnginfo, io.Hidden.unique_id],
            is_output_node=True,  # 即使输出端口未连线也要执行（流经即记录）
        )

    @classmethod
    def execute(cls, image, history_key=-1, store_full_image=True,
                history_max=DEFAULT_HISTORY_MAX):
        hidden = getattr(cls, "hidden", None)
        prompt = getattr(hidden, "prompt", None)
        extra_pnginfo = getattr(hidden, "extra_pnginfo", None)
        unique_id = getattr(hidden, "unique_id", None)
        # CivitAI/A1111 参数串：同一批执行只提取一次（含模型/LoRA 哈希，有大文件 IO）。
        # 失败不致命——空串时仅不嵌参数串，图片照常缓存。
        parameters = ""
        try:
            h, w = int(image.shape[1]), int(image.shape[2])
            parameters = build_parameters(
                _extract_info(prompt, unique_id, w, h, with_hash=True))
        except Exception as e:
            print(f"[ImageCache] 警告：CivitAI 参数串生成失败（不影响缓存）：{e}")
        # 缓存写入统一走 cache_image_batch（与整合节点共用同一实现，避免两套去重逻辑）
        _, items = cache_image_batch(
            image, history_key, history_max, store_full_image,
            prompt, extra_pnginfo, parameters,
        )
        # ui.items 必须是列表：后端会把每个 ui 值当可迭代对象展开成 output 数组
        return io.NodeOutput(image, ui={"items": items})


# 启动补删：上次保存成功但 _f 删除失败时，按已保存账再清一次，避免永久双份占盘。
# 只处理 output 文件确实还在的账目；异常只告警，不影响插件加载。
try:
    if _SAVED:
        _RETRIED = retry_saved_full_cleanup()
        if _RETRIED:
            print(f"[ImageCache] 启动补删：已清理 {_RETRIED} 组已保存缓存原图")
except Exception as _e:  # pragma: no cover
    print(f"[ImageCache] 警告：启动补删失败（不影响运行）：{_e}")
