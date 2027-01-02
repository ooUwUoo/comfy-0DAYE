# -*- coding: utf-8 -*-
"""
Save Image MetaData —— 简洁版 CivitAI 兼容元数据保存节点 —— comfy_0DAYE

参考 ComfyUI_SaveImageWithMetaDataUniversal / comfyui-cyberdelia-metadata 的精简实现：
只保留核心链路，不引入规则扫描器 / 环境变量 / JPEG 分级回退等重型机制。

元数据提取（全自动，静态读 hidden prompt 图，无需手动接线）：
  1. 从本节点出发 BFS 上游，找最近的「采样器」节点（特征：有 positive/negative + cfg + seed/noise_seed 输入，
     覆盖 KSampler / KSamplerAdvanced / SamplerCustom 及同名封包装）。
  2. seed/steps/cfg/sampler_name/scheduler/denoise 直接读控件值；遇到连线则沿同名输入跟进
     （覆盖 Seed 节点、KSamplerSelect、BasicScheduler 等拆分式接法）。
  3. 正/负提示词：从采样器 positive/negative 链接找文本编码节点读 text 控件；
     经 FluxGuidance 等「结构节点」可再深入一层。文本由连线运行时生成（LLM 链）时静态读不到，
     请改用 positive_text / negative_text 端口手动接线（优先级最高）。
  4. 模型/LoRA：在采样器上游扫 ckpt_name / unet_name / lora_name 控件；
     模型/LoRA 哈希 = 文件 sha256 前 10 位（AutoV2），命中顺序：user/0DAYE/model_hashes 侧车 →
     模型旁的 <文件>.sha256 / <去扩展名>.sha256（LoraManager 写法）→ 都没有才整文件算一次并写侧车。
     定位文件时先按控件值精确查，失败再逐个补模型扩展名重试，最后按 folder_paths 文件清单做
     「去扩展名文件名」索引（忽略大小写与斜杠方向、可省略所属子目录）。因此 LoraManager 那种
     不带 .safetensors、只写文件名的控件值和 <lora:名:权重> 标签同样能算出哈希。

CivitAI 兼容写法（A1111 格式参数串）：
  - PNG：tEXt 块 parameters=参数串；「完整」模式再嵌 prompt/workflow JSON（可拖回 ComfyUI 恢复工作流）。
  - JPEG：EXIF UserComment=参数串（CivitAI 读取点；EXIF 单段 ~64KB 限制，故不嵌工作流）。
  - LoRA 以 <lora:文件名:权重> 内联标签附在正面提示词后（CivitAI 解析点），另有 Lora hashes 字段。
    标签里的名称只写文件名：去目录、去模型扩展名（提示词里已有的标签同样会被归一化），
    既是 Civitai/A1111 的通行写法，也避免把本地存放路径写进图片元数据。
    Lora hashes 的条目来源 = 扫描到的 LoRA + 正面提示词里 <lora:…> 标签的兜底补齐（去重按
    去扩展名文件名小写，已有条目的权重不动）；某条定位不到文件就只跳过那一条的哈希，
    一条都没有时整行省略（CivitAI 仍能按提示词标签猜名字）。

已知边界（设计取舍，非 bug）：
  - LLM/文本缓存等运行时生成的提示词静态追溯不到 → 用 positive_text/negative_text 手动接线。
  - 一个工作流有多条独立采样流水线时，取「离本节点最近」的采样器。
  - 模型哈希首次计算需读完整模型文件（数秒），之后命中 .sha256 边车缓存。
"""

import hashlib
import json
import os
import re
from collections import deque

import numpy as np
from PIL import Image
from PIL.PngImagePlugin import PngInfo

import folder_paths
from comfy.cli_args import args
from comfy_api.latest import io

from .text_cache import USER_DATA_DIR, latest_history_text
from .shared_temp_store import PNG_COMPRESS_LEVEL, write_png

# ---------------------------------------------------------------------------
# 静态图追溯工具（全部只读 hidden prompt 字典，不触发任何执行）
# ---------------------------------------------------------------------------

# ComfyUI 采样器名 → A1111/CivitAI 显示名（未收录的按 "下划线转空格" 兜底）
_SAMPLER_NAME_MAP = {
    "euler": "Euler", "euler_ancestral": "Euler a",
    "heun": "Heun", "heunpp2": "Heun++ 2S",
    "dpm_2": "DPM2", "dpm_2_ancestral": "DPM2 a",
    "lms": "LMS", "dpm_fast": "DPM fast", "dpm_adaptive": "DPM adaptive",
    "dpmpp_2s_ancestral": "DPM++ 2S a", "dpmpp_sde": "DPM++ SDE",
    "dpmpp_2m": "DPM++ 2M", "dpmpp_2m_sde": "DPM++ 2M SDE",
    "dpmpp_3m_sde": "DPM++ 3M SDE",
    "ddim": "DDIM", "ddpm": "DDPM", "uni_pc": "UniPC", "uni_pc_bh2": "UniPC",
    "lcm": "LCM", "restart": "Restart",
}

# 读取提示词文本时认的控件名（按优先级）
_TEXT_WIDGET_KEYS = ("text", "prompt", "positive", "negative", "text_g", "text_l", "wildcard_text", "caption")
# 允许再深入一层的「结构性」链接名（如 FluxGuidance.conditioning → CLIPTextEncode）；
# 不含 text/prompt：沿文本链接追进去读到的是上游 LLM 的输入控件（错误内容），不如留空
_STRUCT_TEXT_KEYS = ("conditioning", "positive", "negative")

# 采样器参数可藏在次级节点里（KSamplerSelect / BasicScheduler / CFGGuider 等），沿这些链接跟进
_STRUCT_PARAM_KEYS = ("sampler", "scheduler", "sigmas", "guider")


# rgthree Power Lora Loader 的动态 LoRA 字段名：lora_1, lora_2, …
_LORA_LIST_RE = re.compile(r"lora_\d+$")

# easy-use loraStack 的动态 LoRA 字段名：lora_1_name, lora_2_name, …（注意与 rgthree 区分：
# rgthree 的值是 [名称,开关,权重] 列表，easy 的是字符串控件 + 同名 _strength 系列浮点）
_EASY_LORA_NAME_RE = re.compile(r"lora_(\d+)_name$")


def _is_link(v, prompt):
    """判断 prompt 里的输入值是否为链接 [node_id, slot]。
    必须与节点 id 表比对：列表型控件值（尺寸对、lora 堆栈等）会被误判。"""
    return (
        isinstance(v, (list, tuple))
        and len(v) == 2
        and isinstance(v[1], int)
        and str(v[0]) in prompt
    )


def _bfs_upstream(prompt, start_ids, limit=500):
    """从 start_ids 沿链接广度优先向上游走，返回访问到的节点 id（近→远）。"""
    order, seen = [], set()
    dq = deque(str(s) for s in start_ids if s is not None)
    while dq and len(order) < limit:
        nid = dq.popleft()
        if nid in seen or nid not in prompt:
            continue
        seen.add(nid)
        order.append(nid)
        node = prompt.get(nid)
        inputs = node.get("inputs", {}) if isinstance(node, dict) else {}
        for v in inputs.values():
            if _is_link(v, prompt):
                dq.append(str(v[0]))
    return order


def _is_sampler_node(node):
    inputs = node.get("inputs", {}) if isinstance(node, dict) else {}
    return (
        ("positive" in inputs or "negative" in inputs)
        and "cfg" in inputs
        and ("seed" in inputs or "noise_seed" in inputs)
    )


def _resolve_widget(prompt, node_id, names, _depth=0, _seen=None):
    """解析某个数值控件：先查本节点同名输入；是链接则跟进（Seed 节点、KSamplerSelect、
    BasicScheduler 等拆分接法），跟进目标上没有同名控件时兜底读通用 value 控件。"""
    if _seen is None:
        _seen = set()
    if node_id in _seen or _depth > 5:
        return None
    _seen.add(node_id)
    node = prompt.get(node_id)
    if not isinstance(node, dict):
        return None
    inputs = node.get("inputs", {})
    for name in names:
        if name not in inputs:
            continue
        v = inputs[name]
        if _is_link(v, prompt):
            r = _resolve_widget(prompt, str(v[0]), names, _depth + 1, _seen)
            if r is not None:
                return r
        else:
            return v
    if _depth > 0:
        v = inputs.get("value")  # Primitive/常量节点
        if v is not None and not _is_link(v, prompt):
            return v
    for key in _STRUCT_PARAM_KEYS:
        v = inputs.get(key)
        if _is_link(v, prompt):
            r = _resolve_widget(prompt, str(v[0]), names, _depth + 1, _seen)
            if r is not None:
                return r
    return None


def _resolve_text(prompt, node_id, hop=0):
    """从文本编码节点取提示词文本。只沿结构性链接（conditioning/positive/negative）
    深入一层；沿 text/prompt 链接追进去通常是运行时生成文本（LLM 链），读到的是错误控件，不如留空。"""
    node = prompt.get(node_id)
    if not isinstance(node, dict):
        return ""
    inputs = node.get("inputs", {})
    if node.get("class_type") == "TextCacheWithHistory":
        # 本插件的文本缓存节点：优先读后端运行时「最近一次实际输出」——它是同遍执行后的最终输出
        # （含 prefix/trigger_text 触发词前缀；历史条目与 override_text 只是主体，直读会漏掉前缀）。
        # 文本缓存在采样链上游、必先于本节点执行（拓扑序），同一遍运行内即可读到本轮文本。
        # 历史为空（节点摆了但本遍没执行过）再退回静态 override_text 兜底。
        hist = latest_history_text(inputs.get("history_key"))
        if hist:
            return hist
        v = inputs.get("override_text")
        return v if isinstance(v, str) else ""
    if node.get("class_type") == "TextWildcardProcessor":
        # 本插件的通配符节点：最终提示词是运行时生成的（模板+词库+LoRA 标签），
        # 静态读 template 只会拿到 `{a|b}`/`__词库__` 原文，必须读后端本轮写下的 last 文本。
        # state_key 前端通常已自动写成节点编号；仍是 -1 时用本节点 id 兜底。
        try:
            skey = int(inputs.get("state_key", -1))
        except (TypeError, ValueError):
            skey = -1
        if skey < 0:
            try:
                skey = int(node_id)
            except (TypeError, ValueError):
                skey = 0
        try:
            from .wildcard_engine import last_text
            txt = last_text(skey)
        except Exception:
            txt = ""
        return txt or ""
    if node.get("class_type") == "ConditioningZeroOut":
        # 负面被清零节点：条件为空，文本应为空串而不是继续追上游
        return ""
    for k in _TEXT_WIDGET_KEYS:
        v = inputs.get(k)
        if isinstance(v, str) and v.strip():
            return v
    if hop >= 1:
        return ""
    for k in _STRUCT_TEXT_KEYS:
        v = inputs.get(k)
        if _is_link(v, prompt):
            r = _resolve_text(prompt, str(v[0]), hop + 1)
            if r:
                return r
    # 文本载体链接（text/prompt…）只允许通往已知的文本缓存类节点：override_text 是
    # 用户冻结的文本（权威），为空回退其运行时历史；其它运行时生成文本节点（LLM 等）
    # 静态读到的是错误控件，不跟
    for k in ("text", "prompt", "text_g", "text_l"):
        v = inputs.get(k)
        if _is_link(v, prompt):
            t = prompt.get(str(v[0]))
            if isinstance(t, dict) and t.get("class_type") == "TextWildcardProcessor":
                r = _resolve_text(prompt, str(v[0]), hop + 1)
                if r:
                    return r
            if isinstance(t, dict) and t.get("class_type") == "TextCacheWithHistory":
                t_inputs = t.get("inputs", {})
                # 同主分支：运行时「最近一次实际输出」= 同遍最终输出（含触发词前缀），优先；空再退回静态 override
                th = latest_history_text(t_inputs.get("history_key"))
                if th:
                    return th
                ov = t_inputs.get("override_text")
                return ov if isinstance(ov, str) else ""
    return ""


def _model_chain(prompt, start_link, limit=50):
    """沿 "model" 链接从采样器逐级向上走（LoraLoader → … → CheckpointLoader 是线性链），
    返回链上节点 id（近→远）。比 BFS 准确：LoRA 链顺序 = 应用顺序的倒序。"""
    chain, v = [], start_link
    while _is_link(v, prompt) and len(chain) < limit:
        nid = str(v[0])
        chain.append(nid)
        node = prompt.get(nid)
        v = (node.get("inputs", {}) if isinstance(node, dict) else {}).get("model")
    return chain


def _rgthree_lora_item(v):
    """rgthree Power Lora Loader 单条目值。
    兼容两种序列化形态：
    - 旧版 list: [名称, 开关, 权重]
    - 新版 dict: {"on": bool, "lora": str, "strength": number, "strengthTwo": number|None}
      （ComfyUI 新前端把组合 widget 序列化为 dict；strengthTwo 为 clip 强度，省略/空表示与 model 同值）
    返回 (名称, model强度, clip强度)；禁用/空槽/格式不符返回 None。"""
    if isinstance(v, dict):
        if v.get("on") is False:
            return None
        name = v.get("lora")
        if not isinstance(name, str) or not name or name.lower() == "none":
            return None
        sm = v.get("strength")
        sc = v.get("strengthTwo")
        return (
            name,
            sm if isinstance(sm, (int, float)) else None,
            sc if isinstance(sc, (int, float)) else None,
        )
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        name, enabled = v[0], v[1]
        sm = v[2] if len(v) >= 3 and isinstance(v[2], (int, float)) else None
        if not enabled or not isinstance(name, str) or not name or name.lower() == "none":
            return None
        return (name, sm, None)
    return None


# LoraManager「LoRA Text Loader」的 <lora:名:模型强度(:clip强度)> 语法标签
_LORA_TAG_RE = re.compile(r"<lora:([^:>]+):([0-9.]+)(?::[0-9.]+)?>", re.IGNORECASE)

# 参数串里的任意 <lora:…> 标签（名称可含目录、可带扩展名、可缺权重、可带 LBW 等附加段）。
# 名称段额外容忍 `F:\` 这类盘符（冒号本是字段分隔符，这种不规范写法也要能归一）。
_LORA_INLINE_RE = re.compile(r"<lora:((?:[A-Za-z]:[\\/])?[^:>]+)((?::[^>]*)?)>", re.IGNORECASE)

# 元数据里要剥掉的模型扩展名（LoRA 也可能是 ckpt/pt/bin/gguf）
_MODEL_EXTS = (".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".sft")


def lora_basename(name):
    """LoRA 名 → 元数据用的文件名：去目录（\\ 或 /）、去模型扩展名。
    A1111/CivitAI 的通行的写法是 <lora:文件名:权重>，不带目录也不带扩展名；
    目录会让 Civitai 匹配不到资源，同时暴露本地存放结构。"""
    s = str(name or "").strip().replace("\\", "/")
    s = s.rsplit("/", 1)[-1]
    low = s.lower()
    for ext in _MODEL_EXTS:
        if low.endswith(ext):
            return s[: -len(ext)]
    return s


def _lora_tag_weight(tail):
    """<lora:名:权重> 的字段尾巴 → model 权重。tail 形如 ":0.8" / ":0.8:0.6" / ":lbw=…"；
    取第一个能解析成数字的字段（LBW 等附加段自然跳过），都没有则按 A1111 惯例记 1.0。"""
    if not tail:
        return 1.0
    for part in str(tail).lstrip(":").split(":"):
        try:
            return float(part.strip())
        except (TypeError, ValueError):
            continue
    return 1.0


def normalize_lora_tags(text):
    """把文本里所有 <lora:…> 标签的名称归一为文件名（权重 / LBW 等附加段原样保留）。

    元数据写盘前的唯一规范化入口：提示词文本可能来自本插件通配符节点、LoraManager
    文本加载器（其「完整路径」模式会写出子目录）或用户手写，任何一种都可能在标签里
    带本地目录；这里统一去掉目录与扩展名，与 Civitai / A1111 / LoraManager legacy
    默认的 <lora:文件名:权重> 写法对齐。非标签文本一律不动。"""
    if not isinstance(text, str) or "<lora:" not in text.lower():
        return text

    def _repl(m):
        base = lora_basename(m.group(1))
        return f"<lora:{base}{m.group(2)}>" if base else m.group(0)

    return _LORA_INLINE_RE.sub(_repl, text)


def _parse_lora_syntax_items(text):
    """从 LoraManager LoRA Text Loader 的 lora_syntax 文本提取 [(名称, model强度)]。"""
    out = []
    for m in _LORA_TAG_RE.finditer(text):
        try:
            st = float(m.group(2))
        except ValueError:
            st = None
        out.append((m.group(1).strip(), st))
    return out


def _lora_bundle_items(v):
    """LoraManager「Lora Loader (LoraManager)」loras 组合控件值 → [(名称, model强度)]。
    兼容三种序列化形态：{"__value__": [...]}（现行）/ 直接 list / JSON 字符串；
    条目支持 {name,strength,clipStrength,active} 与 (名称, model强度, clip强度) 元组
    （后者亦兼容 LORA_STACK 透传，如 Inspire 堆栈）。仅收启用条目。"""
    if isinstance(v, dict) and isinstance(v.get("__value__"), list):
        items = v["__value__"]
    elif isinstance(v, list):
        items = v
    elif isinstance(v, str) and v.lstrip().startswith("["):
        try:
            items = json.loads(v)
        except Exception:
            return []
    else:
        return []
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, (list, tuple)) and it and isinstance(it[0], str) and it[0]:
            st = it[1] if len(it) > 1 and isinstance(it[1], (int, float)) else None
            out.append((it[0], st))
            continue
        if not isinstance(it, dict) or it.get("active", True) is False:
            continue
        name = it.get("name")
        if not isinstance(name, str) or not name or name.lower() == "none":
            continue
        st = it.get("strength")
        out.append((name, st if isinstance(st, (int, float)) else None))
    return out


def _stack_link_items(prompt, node_id, _depth=0):
    """LORA_STACK 链接目标节点 → [(名称, model强度, clip强度)]，堆栈内按应用顺序（先上游后本级）。

    兼容三类来源（形态靠控件名识别，不看 class_type）：
    - easy loraStack：lora_{N}_name + lora_{N}_(model_|clip_)?strength 槽位；
    - easy loraSwitcher：50 槽只应用 select 选中的一个（共享 lora_strength，model=clip 同值）；
      选中槽为 None 时运行时整个输出 None（连上游堆栈一起丢弃），如实模拟。
      两者 toggle 关时本级停用、上游透传（与 easy-use 运行时一致）。
    - LoraManager Randomizer/Stacker 等：loras 组合控件 / lora_syntax 文本。
    堆栈经 optional_lora_stack / lora_stack 串联时递归。
    LoraManager Cycler/Pool 的实际条目靠运行时扫描器按索引/过滤从全库选出，
    prompt 里没有名单，静态拿不到（自然收空）。"""
    if _depth > 5 or node_id not in prompt:
        return []
    node = prompt.get(node_id)
    inputs = node.get("inputs", {}) if isinstance(node, dict) else {}
    out = []
    # 上游堆栈透传（easy 与 LoraManager 两种链接名都认；内联 LORA_STACK 列表兜底）
    for up_key in ("optional_lora_stack", "lora_stack"):
        up = inputs.get(up_key)
        if _is_link(up, prompt):
            out.extend(_stack_link_items(prompt, str(up[0]), _depth + 1))
        elif isinstance(up, list):
            out.extend((nm, st, None) for nm, st in _lora_bundle_items(up))
    if inputs.get("toggle") in (False, "False", "false", "off"):
        return out
    # easy loraSwitcher：只取 select 选中槽（识别特征 = select 控件 + 共享 lora_strength）
    sel = inputs.get("select")
    if isinstance(sel, int) and not isinstance(sel, bool) and "lora_strength" in inputs:
        nm = inputs.get(f"lora_{sel}_name")
        if not (isinstance(nm, str) and nm and nm.lower() != "none"):
            return []  # 运行时：选中槽为空 → 输出 None（上游堆栈也丢弃）
        st = inputs.get("lora_strength")
        st = st if isinstance(st, (int, float)) else None
        out.append((nm, st, st))
        return out
    # easy loraStack 槽位
    for key, val in inputs.items():
        m = _EASY_LORA_NAME_RE.fullmatch(key)
        if not m or not isinstance(val, str) or not val or val.lower() == "none":
            continue
        i = m.group(1)
        # advanced 模式有 model/clip 分项强度；simple 模式只有 strength（两者同值）
        ms = inputs.get(f"lora_{i}_model_strength")
        if not isinstance(ms, (int, float)):
            ms = inputs.get(f"lora_{i}_strength")
        cs = inputs.get(f"lora_{i}_clip_strength")
        out.append((
            val,
            ms if isinstance(ms, (int, float)) else None,
            cs if isinstance(cs, (int, float)) else None,
        ))
    # LoraManager 形态：loras 组合控件（仅 active 条目）+ lora_syntax 文本
    if "loras" in inputs:
        out.extend((nm, st, None) for nm, st in _lora_bundle_items(inputs.get("loras")))
    syn = inputs.get("lora_syntax")
    if isinstance(syn, str) and syn:
        out.extend((nm, st, None) for nm, st in _parse_lora_syntax_items(syn))
    return out


# easy-use「XYplot_Lora」（XY 轴: LoRA）的动态字段名：lora_name_1, lora_name_2, …（名在前，
# 注意与 easy loraStack 的 lora_{N}_name 相反；与 JosiaLoraStack 区分靠姊妹强度键 model_str_{i}）
_XY_LORA_NAME_RE = re.compile(r"lora_name_(\d+)$")


def _xy_lora_axis_items(prompt, node_id):
    """easy「XYplot_Lora」轴节点 → [(名称, model强度, clip强度)]。

    该节点输出 X_Y、经 x_values/y_values 链接挂在 easy xyPlot 上（不在 model 链），
    轴上每个 LoRA 应用于网格的一列/行。形态：lora_name_{i} + model_str_{i}/clip_str_{i}，
    lora_count 个活跃槽；input_mode 不含 "Weights" 时运行时全部改用共享
    model_strength/clip_strength（如实模拟）。识别特征 = model_str_{i} 姊妹键存在
    （JosiaLoraStack 的强度键是 strength_model_{i}，不匹配即跳过，不识别 Josia）。
    节点自身的 optional_lora_stack 基础堆栈不在这里跟——轴节点本身也会被主扫描访问，
    由主循环的侧链钩子统一收集，避免重复计数。"""
    node = prompt.get(node_id)
    inputs = node.get("inputs", {}) if isinstance(node, dict) else {}
    if not any(k.startswith("model_str_") for k in inputs):
        return []
    out = []
    count = inputs.get("lora_count")
    limit = count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 10
    no_weights = "Weights" not in str(inputs.get("input_mode", ""))
    for key, val in inputs.items():
        m = _XY_LORA_NAME_RE.fullmatch(key)
        if not m or int(m.group(1)) > limit:
            continue
        if not isinstance(val, str) or not val or val.lower() == "none":
            continue
        i = m.group(1)
        if no_weights:
            ms, cs = inputs.get("model_strength"), inputs.get("clip_strength")
        else:
            ms, cs = inputs.get(f"model_str_{i}"), inputs.get(f"clip_str_{i}")
        out.append((
            val,
            ms if isinstance(ms, (int, float)) else None,
            cs if isinstance(cs, (int, float)) else None,
        ))
    return out


def _collect_loras_from_node(prompt, nid):
    """从单个节点收集所有 LoRA 条目 [(名称, model强度, clip强度)]。
    覆盖：lora_name（标准 LoraLoader）、lora_N（rgthree）、loras（LoraManager）、
    lora_syntax（LoRA Text Loader）、lora_stack 内联列表、lora_{N}_name（easy loraStack），
    以及 optional_lora_stack/lora_stack 链接指向的堆栈节点（_stack_link_items 递归）。
    xyPlot LoRA 轴（x_values/y_values 链接）也一并跟进。"""
    if nid not in prompt:
        return []
    node = prompt[nid]
    inputs = node.get("inputs", {}) if isinstance(node, dict) else {}
    out = []
    ln = inputs.get("lora_name")
    if isinstance(ln, str) and ln:
        out.append((ln, inputs.get("strength_model"), inputs.get("strength_clip")))
    for stk in ("optional_lora_stack", "lora_stack"):
        sv = inputs.get(stk)
        if _is_link(sv, prompt):
            out.extend(_stack_link_items(prompt, str(sv[0])))
    for ax in ("x_values", "y_values"):
        av = inputs.get(ax)
        if _is_link(av, prompt):
            out.extend(_xy_lora_axis_items(prompt, str(av[0])))
    for key, val in inputs.items():
        if _LORA_LIST_RE.fullmatch(key):
            item = _rgthree_lora_item(val)
            if item:
                out.append((item[0], item[1], item[2]))
    if "loras" in inputs:
        for nm, st in _lora_bundle_items(inputs.get("loras")):
            out.append((nm, st, None))
    lst = inputs.get("lora_stack")
    if isinstance(lst, list) and not _is_link(lst, prompt):
        for nm, st in _lora_bundle_items(lst):
            out.append((nm, st, None))
    syn = inputs.get("lora_syntax")
    if isinstance(syn, str) and syn:
        for nm, st in _parse_lora_syntax_items(syn):
            out.append((nm, st, None))
    return out


def _scan_models(prompt, sampler_id, fallback_order, start_node_id=None, lora_start_node_id=None):
    """找主模型与 LoRA。返回 (模型文件名, 模型目录类型, [(lora名, sm, sc)]，按应用顺序)。
    start_node_id（model_node_id 兜底）非空时从该节点起沿其 model 链上溯；
    否则沿采样器 model 链走；两者都拿不到时退回 BFS 顺序扫描。
    lora_start_node_id（lora_node_id 兜底）非空时，额外从该节点扫 LoRA（含其
    lora_stack/optional_lora_stack 链接），结果追加到链扫描的 LoRA 之后并去重。
    LoRA 识别：lora_name（标准 LoraLoader）+ lora_N（rgthree Power Lora Loader 动态字段）
    + loras/lora_stack/lora_syntax（LoraManager）+ lora_{N}_name（easy-use loraStack）。
    LORA_STACK 侧链（不在 model 链上）：optional_lora_stack（easy loraStackApply/fullLoader）
    与 lora_stack（LoraManager Lora Loader/LoRA Text Loader）链接统一跟进 _stack_link_items
    （easy loraStack/loraSwitcher、LoraManager Randomizer/Stacker；串联递归、上游先应用）；
    easy xyPlot 的 LoRA 轴（XYplot_Lora）经 x_values/y_values 链接跟进 _xy_lora_axis_items。"""
    model_name, model_kind = None, None
    loras = []
    chain = []
    if start_node_id is not None and start_node_id in prompt:
        chain = [start_node_id] + _model_chain(
            prompt, prompt[start_node_id].get("inputs", {}).get("model"))
    elif sampler_id is not None:
        s_inputs = prompt[sampler_id].get("inputs", {})
        chain = _model_chain(prompt, s_inputs.get("model"))
    scan = chain if chain else fallback_order
    for nid in scan:
        node = prompt.get(nid)
        inputs = node.get("inputs", {}) if isinstance(node, dict) else {}
        loras.extend(_collect_loras_from_node(prompt, nid))
        if model_name is None:
            for key, kind in (("ckpt_name", ("checkpoints",)),
                              ("unet_name", ("diffusion_models", "unet"))):
                v = inputs.get(key)
                if isinstance(v, str) and v:
                    model_name, model_kind = v, kind
                    break
    # 模型名兜底：model 链 + BFS 都没找到（如模型经 Anything Everywhere 广播、不在显式 model
    # 链上）时，全图扫描 ckpt_name/unet_name。多模型工作流请用 model_node_id 精确指定。
    if model_name is None:
        scanned = set(scan)
        for nid, node in prompt.items():
            if nid in scanned or not isinstance(node, dict):
                continue
            inputs = node.get("inputs", {})
            for key, kind in (("ckpt_name", ("checkpoints",)),
                              ("unet_name", ("diffusion_models", "unet"))):
                v = inputs.get(key)
                if isinstance(v, str) and v:
                    model_name, model_kind = v, kind
                    break
            if model_name:
                break
    if chain:
        loras.reverse()  # 链是近→远（应用倒序）→ 反转为加载器→采样器的应用顺序
    # lora_node_id 兜底：额外从指定节点扫 LoRA，追加到链扫描结果之后并去重（按名称）
    if lora_start_node_id is not None and lora_start_node_id in prompt:
        extra = _collect_loras_from_node(prompt, lora_start_node_id)
        seen = {ln for ln, _, _ in loras}
        for item in extra:
            if item[0] not in seen:
                loras.append(item)
                seen.add(item[0])
    return model_name, model_kind, loras


# 补扩展名重试的候选（顺序即优先级；与 _MODEL_EXTS 同源，另含 folder_paths 认得但标签不剥的两种）
_HASH_EXT_CANDIDATES = (".safetensors", ".sft", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".pt2", ".pkl")


def _name_index_key(filename):
    """文件名 → 索引键：去目录、去扩展名、小写。
    用 lora_basename 而不是 os.path.splitext：`xxx_v0.0.0-step00002000` 里的点不是扩展名，
    splitext 会把它切成 `xxx_v0.0`，导致查不到文件、标签也写错。"""
    s = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = lora_basename(s)
    if base == s:
        root, ext = os.path.splitext(s)
        if ext.lower() in (".pt2", ".pkl"):
            base = root  # 只有 folder_paths 认、_MODEL_EXTS 不剥的两种才真的按扩展名切
    return base.lower()


def _rel_index_key(rel):
    """相对路径 → 索引键：目录原样保留（只统一斜杠与大小写），文件名去扩展名。"""
    s = str(rel or "").replace("\\", "/").strip("/")
    head, _, tail = s.rpartition("/")
    tail = _name_index_key(tail)
    return f"{head}/{tail}".lower() if head else tail


def _filename_index_lookup(filename, kinds):
    """按「去扩展名文件名」在 folder_paths 文件清单里查原始相对名（带扩展名、原始大小写）。
    先比完整相对路径（同名不同目录时据此区分），再退回只比文件名（调用方省略了子目录）；
    两者都忽略大小写与斜杠方向。清单本身有序，多候选时结果稳定（取先出现者）。"""
    want_rel = _rel_index_key(filename)
    want_base = _name_index_key(filename)
    if not want_base:
        return None
    by_rel, by_base = {}, {}
    for kind in kinds:
        try:
            names = folder_paths.get_filename_list(kind)
        except Exception:
            continue
        for rel in names:
            by_rel.setdefault(_rel_index_key(rel), rel)
            by_base.setdefault(_name_index_key(rel), rel)
    return by_rel.get(want_rel) or by_base.get(want_base)


def _find_model_path(filename, kinds):
    """模型/LoRA 文件名 → 绝对路径，三级兜底，任一级命中即返回：
      ① 原样精确匹配（标准 LoraLoader / rgthree 的控件值都带扩展名，一次就中）；
      ② 逐个补模型扩展名重试（LoraManager 的 loras 控件与 <lora:名:权重> 标签都不带扩展名，
         而本机 ComfyUI 的 get_full_path 只做 isfile 精确匹配、不会自己补扩展名）；
      ③ 用 folder_paths 文件清单做「去扩展名文件名」索引（忽略大小写/斜杠方向、可省略子目录）。
    都查不到返回 None（文件被删/改名等），调用方据此只跳过那一条的哈希。"""
    name = str(filename or "").strip()
    if not name:
        return None
    for kind in kinds:
        try:
            p = folder_paths.get_full_path(kind, name)
        except Exception:
            p = None
        if p:
            return p
    low = name.lower()
    for ext in _HASH_EXT_CANDIDATES:
        if low.endswith(ext):
            continue
        for kind in kinds:
            try:
                p = folder_paths.get_full_path(kind, name + ext)
            except Exception:
                p = None
            if p:
                return p
    rel = _filename_index_lookup(name, kinds)
    if rel:
        for kind in kinds:
            try:
                p = folder_paths.get_full_path(kind, rel)
            except Exception:
                p = None
            if p:
                return p
    return None


# 模型哈希缓存：新位置在 user/0DAYE/model_hashes/（模型盘只读、网络盘也能缓存），
# 同时兼容读取旧版写在模型文件旁的 <模型>.sha256。
_MODEL_HASH_DIR = os.path.join(USER_DATA_DIR, "model_hashes")
_MODEL_HASH_MEM = {}  # 绝对路径 -> hash10：侧车写失败时的进程内兜底，避免每次保存重算
_HASH_MB_PER_SEC = 300  # 本机 sha256 实测约 300 MB/s（CPU 受限），仅用于首次计算耗时提示


def _hash_cache_file(path):
    """模型路径 → 用户目录下的侧车文件名（路径做 sha1，避免超长/非法字符）。"""
    key = hashlib.sha1(os.path.normcase(os.path.abspath(path)).encode("utf-8")).hexdigest()
    return os.path.join(_MODEL_HASH_DIR, key + ".sha256")


def _hash_sidecars(path):
    """模型文件旁的 sha256 侧车候选：<文件>.sha256（本插件旧版写法）与
    <去扩展名>.sha256（LoraManager / WebUI 预览器写法，如 Turbo-ANIMA-v4.sha256）。"""
    out = [path + ".sha256"]
    stem = path
    for ext in _HASH_EXT_CANDIDATES:
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    if stem != path:
        out.append(stem + ".sha256")
    return out


def _read_hash_cache(path, cache):
    """读侧车：先新位置，再模型旁「带扩展名 / 去扩展名」两种 .sha256；都没有/内容非法返回 None。"""
    for f in (cache, *_hash_sidecars(path)):
        try:
            with open(f, "r", encoding="utf-8", errors="ignore") as fh:
                token = fh.read().strip().split()
        except OSError:
            continue
        if token and len(token[0]) >= 10:
            return token[0][:10]
    return None


def _write_hash_cache(cache, digest):
    """原子写侧车（tmp + replace）。失败返回 False——调用方已写进程内缓存，不影响本次结果。"""
    try:
        os.makedirs(_MODEL_HASH_DIR, exist_ok=True)
        tmp = cache + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(digest)
        os.replace(tmp, cache)
        return True
    except OSError:
        return False


def _sha256_10(path):
    """模型文件 sha256 前 10 位（AutoV2，CivitAI 识别用）。只算一次，命中顺序：
    进程内缓存 → user/0DAYE/model_hashes 侧车 → 旧版 <模型>.sha256。
    首次计算要整文件读一遍（本机约 300 MB/s，12GB 模型约 40 秒），会先打印预计耗时；
    侧车写不进去（只读/网络盘）时退回进程内缓存，避免每次保存重复计算。失败静默返回 None。"""
    mem = _MODEL_HASH_MEM.get(path)
    if mem:
        return mem
    cache = _hash_cache_file(path)
    hit = _read_hash_cache(path, cache)
    if hit:
        _MODEL_HASH_MEM[path] = hit
        return hit
    try:
        size = os.path.getsize(path)
        print(f"[SaveImageMetadata] 首次计算模型哈希：{os.path.basename(path)}"
              f"（{size / (1 << 30):.2f} GB，预计约 {size / (1 << 20) / _HASH_MB_PER_SEC:.0f} 秒，"
              f"结果缓存后不再重算）")
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        digest = h.hexdigest()
        _MODEL_HASH_MEM[path] = digest[:10]
        _write_hash_cache(cache, digest)
        return digest[:10]
    except OSError:
        return None


def _fmt_num(v):
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _sampler_display(name, scheduler):
    disp = _SAMPLER_NAME_MAP.get(str(name), str(name).replace("_", " "))
    if scheduler == "karras":
        disp += " Karras"
    elif scheduler == "exponential":
        disp += " Exponential"
    return disp


def _parse_lora_override(text, with_hash=True):
    """解析手动 LoRA 覆盖串 → [(显示名, 权重, hash10或None)]。
    每项支持三种写法：<lora:名称:权重> / 名称:权重 / 名称（权重省略记 1.0）；
    分隔符：换行或逗号。名称可含子目录（取 basename 显示，原样用于查文件算哈希）。"""
    items = []
    for token in re.split(r"[\n,]+", text):
        token = token.strip().strip("<>").strip()
        if not token:
            continue
        if token.lower().startswith("lora:"):
            token = token[len("lora:"):].strip()
        name, weight = token, 1.0
        if ":" in token:
            head, _, tail = token.rpartition(":")
            try:
                weight, name = round(float(tail), 6), head.strip()
            except ValueError:
                name = token  # 末尾不是数字（如路径含冒号）→ 整串当名称
        if not name:
            continue
        base = lora_basename(name)
        hash10 = None
        if with_hash:
            path = _find_model_path(name, ("loras",))
            if path:
                hash10 = _sha256_10(path)
        items.append((base, weight, hash10))
    return items


def _extract_info(prompt, unique_id, width, height, with_hash=True, sampler_override=None,
                  model_start=None, lora_start=None):
    """汇总全部自动提取结果。prompt 为空（异常场景）时只剩尺寸。
    with_hash=False 时跳过模型哈希（仅为文件名占位符解析的场景省一次大文件 IO）。
    sampler_override 非空时指定采样器节点 ID（手动兜底），不再走 BFS 自动识别。
    model_start（model_node_id 兜底）非空时从该节点起扫模型/LoRA，不再从采样器链走。
    lora_start（lora_node_id 兜底）非空时额外从该节点扫 LoRA（含其 lora_stack 链接），
    与模型链扫描结果合并去重。"""
    info = {
        "positive": "", "negative": "",
        "seed": None, "steps": None, "cfg": None,
        "sampler_name": None, "scheduler": None, "denoise": None,
        "width": width, "height": height,
        "model_name": None, "model_hash": None,
        "loras": [],  # [(显示名, 权重, hash10或None)]
    }
    if not isinstance(prompt, dict) or not prompt:
        return info

    start = str(unique_id) if unique_id is not None else None
    order = _bfs_upstream(prompt, [start] if start in prompt else list(prompt.keys()))

    # 手动指定采样器节点 ID 时直接采用（不校验是否为采样器，按该节点输入解析）
    sampler_id = None
    if sampler_override is not None and str(sampler_override) in prompt:
        sampler_id = str(sampler_override)
    if sampler_id is None:
        sampler_id = next((nid for nid in order if _is_sampler_node(prompt[nid])), None)
    if sampler_id is not None:
        s_inputs = prompt[sampler_id].get("inputs", {})
        info["seed"] = _resolve_widget(prompt, sampler_id, ["seed", "noise_seed"])
        info["steps"] = _resolve_widget(prompt, sampler_id, ["steps"])
        info["cfg"] = _resolve_widget(prompt, sampler_id, ["cfg"])
        info["sampler_name"] = _resolve_widget(prompt, sampler_id, ["sampler_name"])
        info["scheduler"] = _resolve_widget(prompt, sampler_id, ["scheduler"])
        info["denoise"] = _resolve_widget(prompt, sampler_id, ["denoise"])
        for key, field in (("positive", "positive"), ("negative", "negative")):
            v = s_inputs.get(key)
            if _is_link(v, prompt):
                info[field] = _resolve_text(prompt, str(v[0]))

    model_name, model_kind, loras = _scan_models(prompt, sampler_id, order,
                                                  start_node_id=model_start,
                                                  lora_start_node_id=lora_start)
    if model_name:
        info["model_name"] = os.path.splitext(os.path.basename(model_name))[0]
        if with_hash:
            path = _find_model_path(model_name, model_kind or ())
            if path:
                info["model_hash"] = _sha256_10(path)
    for ln, sm, sc in loras:
        base = lora_basename(ln)
        weight = sm if isinstance(sm, (int, float)) else (sc if isinstance(sc, (int, float)) else 1.0)
        hash10 = None
        if with_hash:
            path = _find_model_path(ln, ("loras",))
            if path:
                hash10 = _sha256_10(path)
        info["loras"].append((base, weight, hash10))
    # 提示词里的 <lora:名:权重> 兜底：LoraManager「LoRA 文本加载器」把 LoRA 写在 text 标签里
    # （扫描器不解析该输入，条目进不了 info["loras"] 就没有 Lora hashes 字段）。只补扫描器漏掉的：
    # 按去扩展名文件名小写去重，已有条目的权重与顺序原样不动。
    known = {lora_basename(base).lower() for base, _w, _h in info["loras"]}
    for m in _LORA_INLINE_RE.finditer(info.get("positive") or ""):
        base = lora_basename(m.group(1))
        if not base or base.lower() in known:
            continue
        known.add(base.lower())
        hash10 = None
        if with_hash:
            path = _find_model_path(m.group(1), ("loras",))
            if path:
                hash10 = _sha256_10(path)
        info["loras"].append((base, _lora_tag_weight(m.group(2)), hash10))
    return info


_FILENAME_BAD = re.compile(r'[\\/:*?"<>|]')


def _safe_token(v, default="unknown"):
    """占位符值 → 文件名片段：None/空串 → default；文件名非法字符替换为 -。"""
    if v is None or (isinstance(v, str) and not v.strip()):
        return default
    s = _fmt_num(v) if isinstance(v, float) else str(v)
    return _FILENAME_BAD.sub("-", s.strip())


def _apply_filename_placeholders(prefix, info):
    """本节点自有占位符（官方另认 %date:...% / %batch_num%），对标参考节点规则：
    %seed% %steps% %cfg% %sampler% %scheduler% %denoise% %model% %width% %height%
    %prompt%（正面提示词首行，默认截断 50 字符）。解析不到 → unknown。
    百分比截断写法：%<名称><P>% 取前 P% 长度（model/prompt/sampler/scheduler 可用，
    P 为 0–100 任意数值含小数，如 %model20%、%prompt15%）；p=0 空串、p≥100 全串。"""
    if not isinstance(prefix, str) or "%" not in prefix:
        return prefix
    pos = (info.get("positive") or "").split("\n")[0].strip()
    mapping = {
        "%seed%": _safe_token(info.get("seed")),
        "%steps%": _safe_token(info.get("steps")),
        "%cfg%": _safe_token(info.get("cfg")),
        "%sampler%": _safe_token(info.get("sampler_name")),
        "%scheduler%": _safe_token(info.get("scheduler")),
        "%denoise%": _safe_token(info.get("denoise")),
        "%model%": _safe_token(info.get("model_name")),
        "%width%": _safe_token(info.get("width")),
        "%height%": _safe_token(info.get("height")),
        "%prompt%": _safe_token(pos[:50]),
    }
    for k, v in mapping.items():
        if k in prefix:
            prefix = prefix.replace(k, v)
    # 带百分比后缀的长度截断：%model20% = 模型名称长度的前 20%（同理 %prompt15% %sampler12% %scheduler8%）；
    # 百分比 0–100 任意数值（含小数），按字符数向下取整且至少 1 个字符；p=0 输出空串、p≥100 取全串；
    # 值缺失按 unknown 兜底（与基础占位符一致），净化非法字符后再截断。
    _trunc_bases = {
        "model": info.get("model_name"),
        "prompt": pos,
        "sampler": info.get("sampler_name"),
        "scheduler": info.get("scheduler"),
    }
    for _name, _val in _trunc_bases.items():
        def _trunc_repl(m, _v=_val):
            _p = float(m.group(1))
            if _v is None or (isinstance(_v, str) and not _v.strip()):
                return "unknown"
            _s = str(_v).strip()
            if _p <= 0:
                return ""
            if _p >= 100:
                return _FILENAME_BAD.sub("-", _s)
            _cut = max(1, int(len(_s) * _p / 100))
            return _FILENAME_BAD.sub("-", _s[:_cut])
        prefix = re.sub(r"%" + _name + r"(\d+(?:\.\d+)?)%", _trunc_repl, prefix)
    # %date:FORMAT% —— 本机核心 folder_paths.compute_vars 不支持该语法，
    # 在此展开为实际日期（Java 风格 yyyy/yy/MM/dd/HH/hh/mm/ss → strftime），
    # 并把展开结果里的 Windows 非法字符（尤其是 :）替换为 -，避免 os.makedirs 报 WinError 267。
    if "%date:" in prefix:
        import datetime as _dt
        _now = _dt.datetime.now()

        def _fmt_date(m):
            fmt = m.group(1)
            for k, v in (("yyyy", "%Y"), ("yy", "%y"), ("MM", "%m"), ("dd", "%d"),
                         ("HH", "%H"), ("hh", "%I"), ("mm", "%M"), ("ss", "%S")):
                fmt = fmt.replace(k, v)
            try:
                out = _now.strftime(fmt)
            except Exception:
                return m.group(0)
            return re.sub(r'[\\/:*?"<>|]', "-", out)

        prefix = re.sub(r"%date:([^%]+)%", _fmt_date, prefix)
    return prefix


# ---------------------------------------------------------------------------
# 前端「路径标签」面板的状态持久化（用户私有数据：filename_prefix 历史 / 我的模板 / 有序标签表）
# 存 ComfyUI/user/0DAYE/save_image_metadata_prefix.json：插件更新/重装/换浏览器均不丢。
# 读写只经 __init__.py 的 HTTP 路由（GET/POST /comfy_0DAYE/save_image/prefix_state）。
# ---------------------------------------------------------------------------

PREFIX_HISTORY_MAX = 10  # 最近使用条数上限（下拉别太长；2026-11-13 用户要求 5→10）
PREFIX_TEMPLATES_MAX = 10  # 自定义模板条数上限
PREFIX_TAGS_MAX = 40  # 路径标签总条数上限（内置占位符与自定义标签合并成一个有序列表）
PREFIX_LABELS_MAX = 20  # 旧版「仅自定义标签」上限（现在只用作向后兼容镜像的条数）
PREFIX_LABEL_MAX_LEN = 200  # 单条标签最大字符数

# 路径标签默认表（**单一数据源**；前端 FALLBACK_TAGS 只是状态路由不可用时的离线镜像）。
# 首次使用（或老文件还没有 tags 键）时按这个顺序铺开；用户可随意编辑/删除/拖动排序，
# 前端「恢复默认」会把缺失的这些补回列表末尾。
PREFIX_DEFAULT_TAGS = [
    "%seed%", "%steps%", "%cfg%", "%sampler%", "%scheduler%", "%denoise%",
    "%model%", "%model40%", "%width%", "%height%", "%prompt%", "%date:yyyy-MM-dd%", "%batch_num%",
]

_PREFIX_STATE_FILE = os.path.join(USER_DATA_DIR, "save_image_metadata_prefix.json")


def _prefix_str_list(v, cap, max_len=None):
    """只收非空字符串、保序去重、截到 cap 条（max_len 给定时单条截断）；其它一律丢弃。"""
    out = []
    if isinstance(v, list):
        for s in v:
            if not isinstance(s, str) or not s:
                continue
            if max_len:
                s = s[:max_len]
            if s not in out:
                out.append(s)
            if len(out) >= cap:
                break
    return out


def load_prefix_state():
    """读前缀助手状态 {"history": [...], "templates": [...], "tags": [...], "default_tags": [...]}；
    文件缺失/损坏 → 全空；老文件没有 tags 键 → 用默认标签表 + 旧 labels 合成（一次性迁移，
    之后顺序完全由用户拖动决定）；空 tags 列表按用户「删光了」如实保留，不强行复活默认表。"""
    try:
        with open(_PREFIX_STATE_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        raw = None
    if not isinstance(raw, dict):
        raw = {}
    labels = _prefix_str_list(raw.get("labels"), PREFIX_LABELS_MAX, PREFIX_LABEL_MAX_LEN)
    raw_tags = raw.get("tags")
    if isinstance(raw_tags, list):
        tags = _prefix_str_list(raw_tags, PREFIX_TAGS_MAX, PREFIX_LABEL_MAX_LEN)
    else:
        # 迁移：老版本内置占位符是前端常量、文件里只存自定义 labels → 合成默认表 + 旧自定义标签
        tags = _prefix_str_list(list(PREFIX_DEFAULT_TAGS) + labels, PREFIX_TAGS_MAX, PREFIX_LABEL_MAX_LEN)
    return {
        "history": _prefix_str_list(raw.get("history"), PREFIX_HISTORY_MAX),
        "templates": _prefix_str_list(raw.get("templates"), PREFIX_TEMPLATES_MAX),
        "tags": tags,
        "labels": labels,
        "default_tags": list(PREFIX_DEFAULT_TAGS),
    }


def save_prefix_state(state):
    """写前缀助手状态（原子写：tmp + replace；目录不存在自动建）。返回是否成功。
    `tags` 是有序全量标签表（含内置默认标签）；`labels` 只是给旧版前端读的兼容镜像，
    由 tags 里剔掉默认标签后派生（老前端拿它当「我的标签」，行为仍然正确）。"""
    if not isinstance(state, dict):
        return False
    if "tags" in state:
        tags = _prefix_str_list(state.get("tags"), PREFIX_TAGS_MAX, PREFIX_LABEL_MAX_LEN)
        labels = [t for t in tags if t not in PREFIX_DEFAULT_TAGS][:PREFIX_LABELS_MAX]
    else:
        # 旧版前端只会上报 labels（内置占位符是它的常量）→ 反向合成，避免把默认标签写丢
        labels = _prefix_str_list(state.get("labels"), PREFIX_LABELS_MAX, PREFIX_LABEL_MAX_LEN)
        tags = _prefix_str_list(list(PREFIX_DEFAULT_TAGS) + labels, PREFIX_TAGS_MAX, PREFIX_LABEL_MAX_LEN)
    data = {
        "history": _prefix_str_list(state.get("history"), PREFIX_HISTORY_MAX),
        "templates": _prefix_str_list(state.get("templates"), PREFIX_TEMPLATES_MAX),
        "tags": tags,
        "labels": labels,
    }
    try:
        os.makedirs(USER_DATA_DIR, exist_ok=True)
        tmp = _PREFIX_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _PREFIX_STATE_FILE)
        return True
    except Exception as e:
        print(f"[SaveImageMetadata] 警告：前缀助手状态写盘失败：{e}")
        return False


def build_parameters(info):
    """拼 A1111 格式参数串（CivitAI 解析格式）：
        正面提示词 <lora:名:权重>…
        Negative prompt: 负面提示词
        Steps: …, Sampler: …, CFG scale: …, Seed: …, Size: WxH, Model hash: …, Model: …, …
    缺哪个字段就跳过哪个。LoRA 标签一律只写文件名（去目录、去扩展名）：提示词里
    已有的标签先归一，自动扫描到的 LoRA 再补在后面，同一 LoRA 不重复追加。"""
    lines = []
    pos = normalize_lora_tags(info.get("positive") or "")
    neg = normalize_lora_tags(info.get("negative") or "")
    seen = {lora_basename(m.group(1)).lower() for m in _LORA_INLINE_RE.finditer(pos + "\n" + neg)}
    extra = []
    for base, w, _h in info["loras"]:
        key = lora_basename(base)
        if not key or key.lower() in seen:
            continue  # 提示词里已有该 LoRA 的标签（保留原有权重），不再重复追加
        seen.add(key.lower())
        extra.append(f" <lora:{key}:{_fmt_num(w)}>")
    tags = "".join(extra)
    if pos or tags:
        lines.append(pos + tags)
    if neg:
        lines.append(f"Negative prompt: {neg}")

    fields = []
    if info.get("steps") is not None:
        fields.append(f"Steps: {_fmt_num(info['steps'])}")
    if info.get("sampler_name"):
        fields.append(f"Sampler: {_sampler_display(info['sampler_name'], info.get('scheduler'))}")
    if info.get("cfg") is not None:
        fields.append(f"CFG scale: {_fmt_num(info['cfg'])}")
    if info.get("seed") is not None:
        fields.append(f"Seed: {_fmt_num(info['seed'])}")
    fields.append(f"Size: {info['width']}x{info['height']}")
    if info.get("model_hash"):
        fields.append(f"Model hash: {info['model_hash']}")
    if info.get("model_name"):
        fields.append(f"Model: {info['model_name']}")
    denoise = info.get("denoise")
    if isinstance(denoise, (int, float)) and denoise != 1.0:
        fields.append(f"Denoising strength: {_fmt_num(denoise)}")
    lora_hashes = ", ".join(f"{base}: {h}" for base, _w, h in info["loras"] if h)
    if lora_hashes:
        fields.append(f'Lora hashes: "{lora_hashes}"')
    if fields:
        lines.append(", ".join(fields))
    return "\n".join(lines)


def _quality_value(q, default=85):
    """画质档位 → 数值（兼容旧的整数输入）：从 "高 (85)" 之类的文本里取数字，钳制到 1–100。"""
    m = re.search(r"\d+", str(q))
    if not m:
        return default
    return max(1, min(100, int(m.group(0))))


def _user_comment_bytes(text):
    """EXIF UserComment 编码（与 piexif/A1111 同约定，CivitAI 用 exiftool 读取）：
    纯 ASCII → b"ASCII\\0\\0\\0" + ascii；含非 ASCII → b"UNICODE\\0" + utf-16（带 BOM）。"""
    try:
        return b"ASCII\x00\x00\x00" + text.encode("ascii")
    except UnicodeEncodeError:
        return b"UNICODE\x00" + text.encode("utf-16")


def jpeg_exif(parameters):
    """JPEG 的 CivitAI 读取点：EXIF UserComment=A1111 参数串（公共写入口，
    保存元数据 / 图像缓存预览 / 图像对比三个节点共用同一约定）。
    UserComment 必须写进 EXIF 子 IFD（0x8769）——直接 exif[0x9286] 会落根 IFD，
    部分解析器按规范只读子 IFD（2026-10-24 Pillow 实测）。
    参数串为空或 disable_metadata 时返回 None，调用方不要传 exif 参数
    （部分 Pillow 版本对 exif=None 会走 len(exif) 路径直接抛 TypeError）。"""
    if args.disable_metadata or not parameters:
        return None
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9286] = _user_comment_bytes(parameters)
    return exif


# ---------------------------------------------------------------------------
# 脱敏（保存前默认开启：防止 API key / token / 路径用户名 随元数据外泄）
# ---------------------------------------------------------------------------

# JSON 键名脱敏：小写规范化后做子串匹配（覆盖各家 LLM/API 节点的命名差异），
# 白名单放行 max_tokens 等「含 token 但不是密钥」的常规参数
_SENSITIVE_KEY_PARTS = (
    "api_key", "apikey", "token", "secret", "password", "passwd", "credential",
    "authorization", "oauth", "bearer", "cookie", "private_key", "access_key",
    "session_id", "session_key",
)
_SAFE_KEY_NAMES = {"max_tokens", "num_tokens", "token_count", "tokenizer", "tokenizers"}

_REDACTED = "[REDACTED]"

# 字符串值脱敏：(正则, 替换串)。覆盖：OpenAI/Anthropic/HF/GitHub/Google/AWS/Slack/Replicate
# 令牌前缀、JWT、Bearer 头、URL 查询串敏感参数、绝对路径用户名（保留其余路径段，不影响拖回恢复）
_TOKEN_SUBS = [
    (re.compile(r"sk-(?:proj-|ant-)?[A-Za-z0-9_\-]{16,}"), _REDACTED),
    (re.compile(r"hf_[A-Za-z0-9]{20,}"), _REDACTED),
    (re.compile(r"(?:gh[psour]_|github_pat_)[A-Za-z0-9_]{20,}"), _REDACTED),
    (re.compile(r"AIza[0-9A-Za-z_\-]{30,}"), _REDACTED),
    (re.compile(r"AKIA[0-9A-Z]{16}"), _REDACTED),
    (re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"), _REDACTED),
    (re.compile(r"r8_[A-Za-z0-9]{20,}"), _REDACTED),
    (re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), _REDACTED),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9_\-.=]{16,}"), "Bearer " + _REDACTED),
    (re.compile(r"(?i)([?&](?:api_key|apikey|token|key|sig|signature|password)=)[^&\s\"']+"), r"\1" + _REDACTED),
    (re.compile(r"([A-Za-z]:[\\/]Users[\\/])[^\\/\s\"']+"), r"\1[USER]"),
    (re.compile(r"(/home/)[^/\s\"']+"), r"\1[USER]"),
]


def _is_sensitive_key(k):
    nk = str(k).strip().lower().replace("-", "_").replace(" ", "_")
    if nk in _SAFE_KEY_NAMES:
        return False
    return any(p in nk for p in _SENSITIVE_KEY_PARTS)


def _sanitize_text(s):
    for pat, repl in _TOKEN_SUBS:
        s = pat.sub(repl, s)
    return s


def _sanitize_obj(obj):
    """递归脱敏 JSON 结构（嵌入的 prompt / workflow）：敏感键名的值整体打码，
    普通字符串值再过令牌/路径扫描。结构与原数据一致，PNG 仍可拖回恢复。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if _is_sensitive_key(k) and isinstance(v, str) and v:
                out[k] = _REDACTED
            else:
                out[k] = _sanitize_obj(v)
        return out
    if isinstance(obj, list):
        return [_sanitize_obj(v) for v in obj]
    if isinstance(obj, str):
        return _sanitize_text(obj)
    return obj


def write_image_files(arr, img, full_output_folder, base, *,
                      save_png=True, extra=None, quality=85,
                      write_params=False, params="",
                      write_workflow=False, meta_prompt=None,
                      meta_pnginfo=None, save_workflow_json=False,
                      extra_pnginfo=None):
    """把一张图写成输出文件，返回本次实际写出的文件名列表（不含目录）。

    与 SaveImageMetadata.execute 原循环体逐字等价（PNG 主格式 + 可选 JPEG/WEBP +
    可选独立工作流 JSON）。抽成公共函数供「保存图像元数据」「图像缓存预览 + 保存」
    以及一键保存路由共用，落盘字节口径完全一致。
    """
    written = []
    # 兜底：无论参数串来自 build_parameters 还是缓存里的历史快照（_f / pi），
    # 落盘前都把 <lora:…> 标签归一为文件名，元数据不暴露本地目录。
    if write_params:
        params = normalize_lora_tags(params)
    if save_png:
        file = base + ".png"
        pnginfo = PngInfo()
        if write_params:
            pnginfo.add_text("parameters", params)  # CivitAI 读取点
        if write_workflow:
            if meta_prompt is not None:
                pnginfo.add_text("prompt", json.dumps(meta_prompt))
            if meta_pnginfo:
                for key in meta_pnginfo:  # 与官方 SaveImage 同约定：可拖回恢复工作流
                    pnginfo.add_text(key, json.dumps(meta_pnginfo[key]))
        # 编码等级与官方 SaveImage 一致（4），并经会话级编码缓存：与图像缓存预览
        # 节点串联时同像素只压缩一次，tEXt 仍由本节点在落盘时单独插入
        write_png(os.path.join(full_output_folder, file), arr, img, pnginfo,
                  compress_level=PNG_COMPRESS_LEVEL)
        written.append(file)

    if extra == "JPEG":
        file = base + ".jpg"
        jpg = img if img.mode == "RGB" else img.convert("RGB")  # JPEG 不支持 alpha
        exif = Image.Exif()
        if write_params:
            # UserComment 必须进 EXIF 子 IFD（0x8769）——直接 exif[0x9286] 会落根 IFD，
            # 按规范解析的 CivitAI/exiftool 可能读不到（2026-10-24 Pillow 实测）
            exif.get_ifd(0x8769)[0x9286] = _user_comment_bytes(params)
        jpg.save(os.path.join(full_output_folder, file), "JPEG",
                 quality=quality, exif=exif)
        written.append(file)
    elif extra == "WEBP":
        file = base + ".webp"
        exif = Image.Exif()
        if write_params:
            exif.get_ifd(0x8769)[0x9286] = _user_comment_bytes(params)
        # method=4 是 Pillow 的均衡档（默认值，显式写出避免版本差异）：
        # WEBP 的耗时主要在编码器搜索强度，quality 保持用户画质档（默认 85）
        img.save(os.path.join(full_output_folder, file), "WEBP",
                 quality=quality, method=4, exif=exif)
        written.append(file)

    # 独立工作流 JSON：与图片同名 .json（UI 格式，可拖回恢复）；脱敏复用 PNG 那份结果
    if save_workflow_json and extra_pnginfo is not None:
        wf_data = (meta_pnginfo or {}).get("workflow")
        if wf_data is not None:
            json_file = base + ".json"
            try:
                with open(os.path.join(full_output_folder, json_file), "w", encoding="utf-8") as f:
                    json.dump(wf_data, f, ensure_ascii=False, indent=2)
                written.append(json_file)
            except OSError as e:
                print(f"[SaveImageMetadata] 警告：工作流 JSON 保存失败：{e}")
    return written


# ---------------------------------------------------------------------------
# 节点本体
# ---------------------------------------------------------------------------

class SaveImageMetadata(io.ComfyNode):
    """主存 PNG + 可选附带 JPEG/WEBP；CivitAI 参数串模式或原生 ComfyUI 模式；无预览窗口。"""

    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="SaveImageMetadata",
            display_name="保存图像元数据",
            category="0DAYE",
            search_aliases=["save image", "save image metadata", "metadata",
                            "civitai", "civitai metadata", "a1111", "pnginfo", "元数据存图", "存图"],
            inputs=[
                io.Image.Input("images", tooltip="要保存的图像（支持批次）"),
                io.String.Input(
                    "filename_prefix",
                    default="image",
                    tooltip="文件名前缀，可含子目录；占位符：官方 %date:yyyy-MM-dd%、%batch_num%，"
                            "本节点另支持 %seed% %steps% %cfg% %sampler% %scheduler% %denoise% %model% %width% %height% %prompt%，"
                            "以及百分比截断写法 %model20%（取模型名称前 20% 长度，另支持 %prompt15% %sampler12% %scheduler8%）",
                ),
                io.Boolean.Input(
                    "save_png", default=True, label_on="保存", label_off="不存",
                    tooltip="主格式 PNG（无损；唯一可内嵌完整 ComfyUI 工作流的格式）",
                ),
                io.Combo.Input(
                    "extra_format",
                    options=["不保存", "JPEG", "WEBP"],
                    default="JPEG",
                    tooltip="附带格式：在 PNG 之外再同存一张（一次最多两种格式）。JPEG/WEBP 经 EXIF UserComment 写参数串，CivitAI 可读",
                ),
                io.Int.Input(
                    "quality", default=85, min=1, max=100,
                    advanced=True,
                    tooltip="JPEG/WEBP 画质（1–100，PNG 无损不受影响）：超高质量 95、高质量 85、一般质量 78，也可输入任意数值",
                ),
                io.Combo.Input(
                    "mode",
                    options=["CivitAI 元数据", "原生 ComfyUI"],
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
                    "positive_node_id", default=-1, min=-1, max=999999,
                    advanced=True,
                    tooltip="兜底正面提示词抓取：-1=自动追溯；填节点 ID 则直接从该节点的文本控件抓取（抓取为空时回落自动结果）。优先级低于 positive_text 接线",
                ),
                io.Int.Input(
                    "negative_node_id", default=-1, min=-1, max=999999,
                    advanced=True,
                    tooltip="兜底负面提示词抓取：-1=自动追溯；填节点 ID 则直接从该节点的文本控件抓取（抓取为空时回落自动结果）。优先级低于 negative_text 接线",
                ),
                io.Int.Input(
                    "sampler_node_id", default=-1, min=-1, max=999999,
                    advanced=True,
                    tooltip="兜底采样参数抓取：-1=自动追溯；填节点 ID 则把该节点当采样器解析——seed/steps/cfg/采样器/调度器与模型、LoRA 全部从它派生（解析不到时回落自动结果）",
                ),
                io.Int.Input(
                    "seed_override", default=-1, min=-1, max=(1 << 63) - 1,
                    advanced=True,
                    tooltip="手动指定 seed（-1=不覆盖）。优先级最高，覆盖自动追溯与 sampler_node_id 的结果",
                ),
                io.Int.Input(
                    "steps_override", default=-1, min=-1, max=1000000,
                    advanced=True,
                    tooltip="手动指定步数（-1=不覆盖）。优先级最高",
                ),
                io.Int.Input(
                    "model_node_id", default=-1, min=-1, max=999999999,
                    advanced=True,
                    tooltip="模型/LoRA 兜底：-1=沿采样器 model 链自动追溯；填节点 ID（如 rgthree Power Lora Loader、Checkpoint 加载器）则从该节点起扫模型与 LoRA 并沿其 model 链上溯。优先级低于 lora_override",
                ),
                io.Int.Input(
                    "lora_node_id", default=-1, min=-1, max=999999999,
                    tooltip="LoRA 兜底（独立于模型链）：-1=跟随 model_node_id/采样器链自动追溯；填节点 ID（如 LoraManager、rgthree Power Lora Loader、easy-use loraStack）则额外从该节点扫 LoRA（含其 lora_stack/optional_lora_stack 链接）。优先级低于 lora_override",
                ),
                io.String.Input(
                    "lora_override", default="", multiline=True, socketless=True,
                    advanced=True,
                    tooltip="手动指定 LoRA 列表（留空=不覆盖）。每行一项，支持「名称:权重」或「<lora:名称:权重>」，省略权重记 1.0。优先级最高",
                ),
                io.String.Input(
                    "positive_text",
                    optional=True, force_input=True,
                    tooltip="手动指定正面提示词（STRING 线）。接 LLM/文本缓存等动态文本链时用它，优先级高于自动提取",
                ),
                io.String.Input(
                    "negative_text",
                    optional=True, force_input=True,
                    tooltip="手动指定负面提示词（STRING 线），优先级高于自动提取",
                ),
            ],
            outputs=[
                io.Image.Output("images", display_name="images", tooltip="原样透传图像，便于串联后续节点"),
                io.String.Output("parameters", display_name="parameters", tooltip="实际写入图片的 A1111/CivitAI 参数串，可接预览节点查看"),
            ],
            hidden=[io.Hidden.unique_id, io.Hidden.prompt, io.Hidden.extra_pnginfo],
            is_output_node=True,
            description=(
                "保存图像并内嵌 CivitAI 可识别的生成参数（A1111 格式），或切原生 ComfyUI 模式"
                "（与官方 Save Image 一致）。自动追溯提示词/采样参数/模型/LoRA；主存 PNG 加可选附带"
                "JPEG/WEBP；参数串/LoRA/工作流嵌入/独立工作流 JSON/脱敏各有独立开关；提示词与采样参数/模型/LoRA 都支持"
                "节点 ID 兜底（positive/negative/sampler_node_id）与手动覆盖（positive/negative_text、"
                "seed/steps/model/lora_override）。"
            ),
        )

    @classmethod
    def execute(cls, images, filename_prefix="image",
                save_png=True, extra_format="JPEG", mode="CivitAI 元数据",
                embed_parameters=True, embed_lora=True, embed_workflow=False,
                save_workflow_json=False,
                sanitize=True, quality=85,
                positive_node_id=-1, negative_node_id=-1, sampler_node_id=-1,
                seed_override=-1, steps_override=-1,
                model_node_id=-1, lora_node_id=-1, lora_override="",
                positive_text=None, negative_text=None):
        hidden = getattr(cls, "hidden", None)
        prompt = getattr(hidden, "prompt", None)
        extra_pnginfo = getattr(hidden, "extra_pnginfo", None)
        unique_id = getattr(hidden, "unique_id", None)

        # 原生 ComfyUI 模式：完全按官方 Save Image 行为（PNG 只嵌工作流，参数串/EXIF 全关）
        native = str(mode).startswith("原生")
        write_meta = not args.disable_metadata

        # 先解析一次：文件名占位符也要用；哈希只在要写元数据时算
        # 尺寸：images[0] 去批次维后是 (H, W, C) → W=shape[1], H=shape[0]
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

        # 采样参数 / LoRA 手动兜底（优先级最高：覆盖自动追溯与 sampler_node_id 结果）
        if isinstance(seed_override, int) and seed_override >= 0:
            info["seed"] = seed_override
        if isinstance(steps_override, int) and steps_override > 0:
            info["steps"] = steps_override
        if isinstance(lora_override, str) and lora_override.strip():
            info["loras"] = _parse_lora_override(lora_override, with_hash=write_meta)

        # 原始模板（保留 %date% 等占位符）留给前端「前缀助手」记录历史：必须是模板本身，
        # 展开后的实际路径含日期/种子等死值，复用会写错
        raw_prefix = filename_prefix if isinstance(filename_prefix, str) else ""
        filename_prefix = _apply_filename_placeholders(filename_prefix, info)

        output_dir = folder_paths.get_output_directory()
        full_output_folder, filename, counter, subfolder, _ = folder_paths.get_save_image_path(
            filename_prefix, output_dir, images[0].shape[1], images[0].shape[0]
        )

        params = ""
        if write_meta:
            if not embed_lora:
                info["loras"] = []
            params = build_parameters(info)
            if sanitize:
                params = _sanitize_text(params)

        # 参数串是否实际写入文件（原生模式不写出；parameters 输出端口仍给字符串便于预览）
        write_params = write_meta and embed_parameters and not native
        # PNG 是否嵌工作流：原生模式强制嵌（官方行为）；CivitAI 模式看开关（默认关）
        write_workflow = write_meta and (native or embed_workflow)

        # 脱敏只作用于「写入的数据」，不改原对象；结构保持一致，PNG 仍可拖回恢复。
        # 只在本轮确实要写入工作流（PNG 内嵌 / 独立 JSON）时才做整份深拷贝+正则扫描，
        # 默认 CivitAI 模式（不嵌工作流）跳过，省掉每轮一次的整图遍历。
        meta_prompt = prompt
        meta_pnginfo = extra_pnginfo
        if sanitize and (write_workflow or save_workflow_json):
            if prompt is not None:
                meta_prompt = _sanitize_obj(prompt)
            if extra_pnginfo:
                meta_pnginfo = _sanitize_obj(extra_pnginfo)

        # 画质：单控件文本（预设 95/85/78 或任意数值），_quality_value 取数字并钳 1–100、非法回退 85
        q_val = _quality_value(quality)
        extra = {"JPEG": "JPEG", "WEBP": "WEBP"}.get(str(extra_format).upper())
        if not save_png and extra is None:
            print("[SaveImageMetadata] 警告：save_png 关 且 附带格式=不保存，本次不保存任何文件")

        for batch_number, image in enumerate(images):
            arr = np.clip(255.0 * image.cpu().numpy(), 0, 255).astype(np.uint8)
            img = Image.fromarray(arr)
            base = filename.replace("%batch_num%", str(batch_number)) + f"_{counter:05}_"
            write_image_files(
                arr, img, full_output_folder, base,
                save_png=save_png, extra=extra, quality=q_val,
                write_params=write_params, params=params,
                write_workflow=write_workflow, meta_prompt=meta_prompt,
                meta_pnginfo=meta_pnginfo, save_workflow_json=save_workflow_json,
                extra_pnginfo=extra_pnginfo,
            )
            counter += 1  # 同一张图的两种格式共用编号，下一张图再递增

        # 返回 ui：节点本身仍无预览窗口（filename_prefix 是纯字符串条目，不触发图片预览）。
        # 关键：execute 是类方法且必须让后端广播 executed 事件（output_ui 为空则 ComfyUI 不广播），
        # 前端「前缀助手」靠该事件把本次实际使用的前缀写入历史 —— 同 text_cache 的既有约定。
        return io.NodeOutput(images, params, ui={"filename_prefix": [raw_prefix]})
