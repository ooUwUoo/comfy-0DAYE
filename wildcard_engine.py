# -*- coding: utf-8 -*-
"""多功能文本通配符 —— 引擎层（纯逻辑，测试可脱离 ComfyUI 运行）。

职责划分：
  * 语法解析 / 展开 / 计数（语法与 Impact Pack 的 wildcards.py 对齐，但**不读取**它的目录）
  * 词库目录索引（多根目录 + TTL 缓存 + 内容按 mtime 缓存）
  * LoRA 目录索引、随机/轮转取用、触发词 sidecar
  * 轮转状态持久化（user/0DAYE/wildcard_state.json，原子写）
  * 批量计划（按行 / 按组合）、队列清理工具

节点层（text_wildcard.py）只负责 schema 与一次 run_node() 调用。

语法（Impact 同款，仅语法兼容；词库只来自本插件自己的根）：
  {a|b|c}              分支随机
  {2::a|1::b}          带权重分支（权重只影响随机抽取，不影响计数）
  {2$$a|b|c}           多选：抽 2 个（不重复），用 ", " 连接
  {2$$ 和 $$a|b|c}    多选：自定义连接符
  {1-3$$a|b|c}         多选：随机抽 1~3 个
  {1-100}              数值范围（含端点，步长 1）
  {1.0-2.0:0.1}        数值范围（步长 0.1）
  __key__              词库引用（按文件名主干 / 相对路径匹配）
  N#__key__            从词库中抽 N 行（不重复，P(n,N) 种排列）
  __*/name__           任意子目录下的 name
  __*pat*__            通配符匹配（fnmatch）
  行内权重  2.0::文本   词库文件里单行权重
  行首 #               注释行
  转义  \\{ \\} \\| \\: \\$ \\# \\_ \\\\

计数语义（显示用，不参与执行）：
  C(纯文本)=1；C({a|b})=C(a)+C(b)；C(多选)=P(n,k) 累加；C(数值范围)=取值个数；
  C(__key__)=Σ C(各行)；整体 = 各结构点连乘。环引用/超深返回 None（未知）。
  一律饱和在 1e9，避免天文数字拖死前端。
"""

import fnmatch
import hashlib
import json
import math
import os
import random
import re
import threading
import time
from collections import OrderedDict

try:  # 测试桩环境下允许缺失
    import folder_paths
except Exception:  # pragma: no cover
    folder_paths = None


# ---------------------------------------------------------------- 路径与常量

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))


def _base_path():
    """ComfyUI 根目录：优先 folder_paths.base_path，退化为插件上两级。"""
    try:
        p = getattr(folder_paths, "base_path", None)
        if p:
            return p
    except Exception:
        pass
    return os.path.dirname(os.path.dirname(PLUGIN_DIR))


# 以下三个路径在测试里会被直接改写（模块级常量），所有函数均按调用时读取
USER_DATA_DIR = os.path.join(_base_path(), "user", "0DAYE")
_STATE_FILE = os.path.join(USER_DATA_DIR, "wildcard_state.json")
_ROOTS_FILE = os.path.join(USER_DATA_DIR, "wildcard_roots.json")
_ROOTS_TXT_FILE = os.path.join(USER_DATA_DIR, "wildcard_roots.txt")
_USER_WILDCARD_DIR = os.path.join(USER_DATA_DIR, "wildcards")
_PLUGIN_WILDCARD_DIR = os.path.join(PLUGIN_DIR, "wildcards")

INDEX_TTL = 2.0            # 目录索引缓存秒数（拖入新词库文件后 2 秒内可见）
MAX_COUNT = 10 ** 9        # 计数饱和上限
STATE_SEQ_CAP = 512        # seq / lora_seq 各自最多保留多少条游标
STATE_LAST_CAP = 64        # last 最多保留多少条
MULTI_SEP = ", "           # 多选默认连接符
WHOLE_DIR = "（整个目录）"
# 词库文件扩展名（索引与「空根」判定共用）
_WILDCARD_EXTS = (".txt", ".wildcard")
# 虚拟词库引用前缀：模板留空时指向「词库目录 + 词库文件」选择器（见 effective_tokens）
_VIRTUAL_REF_PREFIX = "@sel:"  # wildcard_file 的整目录选项

_LOWER_MAP = {i: i + 32 for i in range(ord("A"), ord("Z") + 1)}
_ESCAPABLE = "{}|:$#_\\"
_REF_RE = re.compile(r"__((?:(?!__).)+?)__")
_MULTI_REF_RE = re.compile(r"(\d+)#(__((?:(?!__).)+?)__)")
_RANGE_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*-\s*(-?\d+(?:\.\d+)?)\s*(?::\s*(-?\d+(?:\.\d+)?))?\s*$")
_MULTI_RANGE_RE = re.compile(r"^\s*(\d+)\s*-\s*(\d+)\s*$")
_WEIGHT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)::(.*)$", re.S)

_parse_cache = {}
_parse_cache_lock = threading.Lock()


# ---------------------------------------------------------------- 文本小工具

def _ascii_lower(s):
    return s.translate(_LOWER_MAP)


def normalize_key(rel_path):
    """相对路径 → 词库键：去扩展名、反斜杠转正斜杠、空格转连字符、ASCII 小写。"""
    p = (rel_path or "").replace("\\", "/").strip().strip("/")
    lower = p.lower()
    for ext in _WILDCARD_EXTS:
        if lower.endswith(ext):
            p = p[:-len(ext)]
            break
    p = re.sub(r"\s+", "-", p)
    return _ascii_lower(p)


def _norm_query(key):
    """查询串归一：不把空格转连字符（先原样匹配，失败再退一步）。"""
    p = (key or "").replace("\\", "/").strip().strip("/")
    lower = p.lower()
    for ext in _WILDCARD_EXTS:
        if lower.endswith(ext):
            p = p[:-len(ext)]
            break
    return _ascii_lower(p)


def _truncate(s, n=80):
    s = "" if s is None else str(s)
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------- 根目录发现

def _resolve_root_path(p):
    """根目录路径解析：绝对路径原样，相对路径按 ComfyUI 根目录展开（含 ~ 与 %VAR%）。"""
    p = os.path.expandvars(os.path.expanduser(str(p).strip()))
    if not p:
        return ""
    if not os.path.isabs(p):
        p = os.path.join(_base_path(), p)
    return p


# 首次运行生成的示例（纯注释 + 可照抄的几行路径；真实配置文件不自动创建）
_ROOTS_EXAMPLE_TXT = """\
# 词库根目录清单（本插件额外扫描的目录）
#
# 一行一个路径；# 开头是注释；空行忽略。
# 想给它起个名字，就写成：标签 | 路径（竖线两侧可有空格）
#
# 支持：绝对路径、UNC 网络路径、%环境变量%、相对 ComfyUI 根目录的相对路径
#
# 例子（把前面的 # 去掉就能用）：
# 通配符 | E:\\通配符
# D:\\Prompts\\wildcards
# 网络盘 | \\\\NAS\\share\\wildcards
# %USERPROFILE%\\Pictures\\prompts
"""


def _ensure_roots_example():
    """首次运行生成 wildcard_roots.example.txt（示例模板；真实配置文件不自动创建）。"""
    path = os.path.join(USER_DATA_DIR, "wildcard_roots.example.txt")
    try:
        if os.path.exists(path):
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(_ROOTS_EXAMPLE_TXT)
    except Exception:
        pass


def _parse_roots_txt_line(line):
    """一行 → {label, path}；注释/空行/坏行返回 None。分隔符竖线（两侧可空格）。"""
    s = (line or "").strip()
    if not s or s.startswith("#"):
        return None
    if "|" in s:
        label, path = s.split("|", 1)
        label, path = label.strip(), path.strip()
    else:
        label, path = "", s
    if not path:
        return None
    p = _resolve_root_path(path)
    if not p:
        return None
    if not label:
        label = os.path.basename(p.rstrip("\\/")) or "自定义"
    return {"label": label, "path": p}


def _load_roots_txt():
    """user/0DAYE/wildcard_roots.txt：一行一个路径，`#` 注释，`标签 | 路径` 可选。

    返回 (有效根, 无效项)；同文件里重复路径只保留第一条。source = "txt"。
    """
    try:
        with open(_ROOTS_TXT_FILE, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except Exception:
        return [], []
    out, invalid, seen = [], [], set()
    for line in lines:
        item = _parse_roots_txt_line(line)
        if not item:
            continue
        key = os.path.normcase(os.path.normpath(item["path"]))
        if key in seen:
            continue
        seen.add(key)
        if os.path.isdir(item["path"]):
            item["source"] = "txt"
            out.append(item)
        else:
            item["source"] = "txt"
            invalid.append(item)
    return out, invalid


def _load_roots_json():
    """user/0DAYE/wildcard_roots.json（兼容旧配置，不推荐）：JSON 数组或 {"roots": [...]}。

    返回 (有效根, 无效项)；无效项 = 配了路径但目录不存在。source = "json"。
    """
    try:
        with open(_ROOTS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return [], []
    if isinstance(raw, dict):
        raw = raw.get("roots") or raw.get("paths") or raw.get("词库根") or []
    if not isinstance(raw, list):
        return [], []
    out, invalid = [], []
    for item in raw:
        if isinstance(item, str) and item.strip():
            label = os.path.basename(item.strip().rstrip("\\/")) or "自定义"
            p = _resolve_root_path(item)
        elif isinstance(item, dict):
            p = _resolve_root_path(item.get("path") or "")
            label = str(item.get("label") or "").strip() or os.path.basename(p.rstrip("\\/")) or "自定义"
        else:
            continue
        if not p:
            continue
        entry = {"label": label, "path": p, "source": "json"}
        (out if os.path.isdir(p) else invalid).append(entry)
    return out, invalid


def _default_label(path):
    """根标签默认值 = 真实文件夹名（用户配置里写了 `标签 | 路径` 时才用标签）。"""
    name = os.path.basename(os.path.normpath(path or ""))
    return name or "词库"


# 说明/示例文件：不算「根里有词库」的依据（否则插件自带的 README + 示例会让空根一直占位）。
# 规则只认这两类：任意层级的 README.txt，以及 example/示例词库.txt 这个自带示例；
# 用户在 example/ 里自己加的 .txt/.wildcard 照样算数。
_DOC_FILE_NAMES = {"readme.txt"}
_DOC_FILE_RELS = {"example/示例词库.txt"}


def _is_doc_file(rel_path):
    """相对根目录的路径是不是说明/示例文件（不参与空根判定）。"""
    r = (rel_path or "").replace("\\", "/").strip("/").lower()
    if not r:
        return False
    return os.path.basename(r) in _DOC_FILE_NAMES or r.endswith(tuple(_DOC_FILE_RELS))


def _root_is_empty(path):
    """根目录里有没有「真正的内容」。

    内容 = 至少一个词库文件（`.txt` / `.wildcard`），说明文件与插件自带示例除外；
    目录本身（哪怕嵌了很多层）不算内容 —— 只放空子目录的根同样不显示。
    递归 scandir，命中第一个真实词库文件就返回，开销可忽略。
    """
    try:
        stack = [path]
        while stack:
            cur = stack.pop()
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                            continue
                        if os.path.splitext(e.name)[1].lower() not in _WILDCARD_EXTS:
                            continue
                        if _is_doc_file(os.path.relpath(e.path, path)):
                            continue
                        return False
                    except (OSError, ValueError):
                        continue
    except OSError:
        return False
    return True


_LEGACY_ROOT_NAMES = {"用户": "user", "个人词库": "user",
                      "插件": "plugin", "内置词库": "plugin"}


def _dir_alias_map():
    """旧根名 → 当前根标签（改名/隐藏空根后，老工作流里存的值仍能解析）。"""
    return {
        "用户": _default_label(_USER_WILDCARD_DIR),
        "个人词库": _default_label(_USER_WILDCARD_DIR),
        "插件": _default_label(_PLUGIN_WILDCARD_DIR),
        "内置词库": _default_label(_PLUGIN_WILDCARD_DIR),
    }


# ---------------------------------------------------------------- 老 Impact 键的兼容
# 本插件已不再读取第三方插件（Impact Pack）的词库目录，但老工作流里存过 `Impact/…`
# 这样的目录键。处理办法：把 `Impact/` 去掉，在现有词库根里按**相对路径**找同名目录
# （或按文件名找同名词库文件），找到就照常解析；找不到给出明确提示，不静默输出空串。
_IMPACT_HEAD = "impact"


def _impact_key(dir_key):
    """把目录键拆成 (是否老 Impact 键, 去掉 Impact 头之后的相对路径)。"""
    k = (dir_key or "").replace("\\", "/").strip().strip("/")
    if k.endswith("/" + WHOLE_DIR):
        k = k[: -len("/" + WHOLE_DIR)]
    head, _sep, tail = k.partition("/")
    if _ascii_lower(head) != _IMPACT_HEAD:
        return False, ""
    return True, tail.strip("/")


def _impact_resolve(rel):
    """相对路径 → 现有根里同名的目录键（按根优先顺序取第一个命中；没有返回 ""）。"""
    want = _ascii_lower(rel or "")
    if not want:
        return ""
    for key in build_index()["dirs"].keys():
        _head, sep, tail = key.partition("/")
        if sep and _ascii_lower(tail) == want:
            return key
    return ""


def _impact_files(file_sel):
    """老 Impact 键定位不到目录时，按相对路径 / 文件名在现有根里找同名词库文件。"""
    rel = (file_sel or "").replace("\\", "/").strip("/")
    if not rel or rel == WHOLE_DIR:
        return []
    low = _ascii_lower(rel)
    files = build_index()["files"]
    hits = [f for f in files
            if _ascii_lower(f["rel"]) == low or _ascii_lower(f["rel"]).endswith("/" + low)]
    if hits:
        return hits
    stem = normalize_key(os.path.splitext(rel.rsplit("/", 1)[-1])[0])
    return [f for f in files if f["stem"] == stem]


def impact_notice(wildcard_dir, wildcard_file=WHOLE_DIR):
    """老 Impact 选择 → 给用户的明确提示（空串 = 不需要提示）。"""
    is_old, rel = _impact_key(wildcard_dir)
    if not is_old:
        return ""
    raw = (wildcard_dir or "").replace("\\", "/").rstrip("/")
    if raw.endswith("/" + WHOLE_DIR):
        raw = raw[: -len("/" + WHOLE_DIR)]
    if raw in build_index()["dirs"]:      # 用户自己就有名为 Impact 的根 → 正常解析，无需提示
        return ""
    new_key = _impact_resolve(rel)
    if new_key:
        return f"原 Impact 词库已不再读取；已按相对路径在现有词库根里找到：{new_key}"
    if _impact_files(wildcard_file):
        return f"原 Impact 词库已不再读取；已按文件名在现有词库根里找到：{wildcard_file}"
    return ("原 Impact 词库已不再读取（不再扫描第三方插件目录）；"
            "请把该词库目录写进 wildcard_roots.txt，再在下拉里重新选择")


def wildcard_roots():
    """词库根目录清单（label 去重）。

    顺序：默认词库根（user/0DAYE/wildcards）→ 插件自带 wildcards → wildcard_roots.txt
          → wildcard_roots.json（兼容）。**不再读取任何第三方插件（含 Impact）的目录。**
    两个默认根不存在时自动创建（让「自带 wildcards」名副其实）。
    **根 = 你配置的路径本身**：label 默认取真实文件夹名（配置里写 `标签 | 路径` 才用标签）；
    没有真实词库文件的根（只剩说明/示例文件）直接不进清单，免得占位把用户自己的路径挤到后面。
    """
    try:
        os.makedirs(_USER_WILDCARD_DIR, exist_ok=True)
    except Exception:
        pass
    try:
        os.makedirs(_PLUGIN_WILDCARD_DIR, exist_ok=True)
    except Exception:
        pass
    _ensure_roots_example()
    raw = [{"label": "", "path": _USER_WILDCARD_DIR, "source": "builtin-user"},
           {"label": "", "path": _PLUGIN_WILDCARD_DIR, "source": "builtin-plugin"}]
    txt, _bad_txt = _load_roots_txt()
    raw.extend(txt)
    custom, _bad_json = _load_roots_json()
    seen_custom = {os.path.normcase(os.path.normpath(r["path"])) for r in txt}
    for r in custom:
        # txt 里已经写过同一个路径就不再重复（txt 优先）
        if os.path.normcase(os.path.normpath(r["path"])) in seen_custom:
            continue
        raw.append(r)

    out, used, seen_real = [], set(), set()
    for item in raw:
        p = item["path"]
        if not p:
            continue
        # 同一物理目录只保留第一次出现的 label（例如 txt 与 json 指向同一个目录）
        try:
            if os.path.isdir(p):
                real = os.path.realpath(p)
                if real in seen_real:
                    continue
                seen_real.add(real)
                if _root_is_empty(p):     # 空根不占位
                    continue
        except Exception:
            pass
        label = item["label"] or _default_label(p)
        base_label = label
        i = 2
        while label in used:
            label = f"{base_label}{i}"
            i += 1
        used.add(label)
        out.append({"label": label, "path": os.path.normpath(p)})
    return out


# ---------------------------------------------------------------- 目录索引

_INDEX = {"ts": 0.0, "data": None}
_INDEX_LOCK = threading.RLock()


def invalidate_index():
    global _CONTENT_BYTES
    with _INDEX_LOCK:
        _INDEX["data"] = None
        _INDEX["ts"] = 0.0
    with _CONTENT_LOCK:
        _CONTENT.clear()
        _DECODE_HINTS.clear()
        _REF_CACHE.clear()
        _CONTENT_BYTES = 0


def missing_roots():
    """「配置里列了、但当前不存在」的词库根（路径写错 / 目录被删 / 移动盘未插）。

    来源只有两处：① wildcard_roots.txt / wildcard_roots.json 里配了但目录不存在（带 source）；
    ② 生效清单里目录已经不存在的项。只做提示：不参与索引，也不影响执行。
    """
    out, seen = [], set()
    try:
        _txt, bad_txt = _load_roots_txt()
        _jsonv, bad_json = _load_roots_json()
        for item in list(bad_txt) + list(bad_json):
            k = os.path.normcase(os.path.normpath(item.get("path") or ""))
            if not k or k in seen:
                continue
            seen.add(k)
            out.append(item)
        for r in wildcard_roots():
            if os.path.isdir(r["path"]):
                continue
            k = os.path.normcase(os.path.normpath(r["path"]))
            if k in seen:
                continue
            seen.add(k)
            out.append({"label": r["label"], "path": r["path"],
                        "source": r.get("source") or "builtin"})
    except Exception:
        return out
    return out


def wildcard_roots_table():
    """所有根的最终生效清单（含不存在的），供排查「为什么某个根没出现」。"""
    out = []
    try:
        for r in wildcard_roots():
            out.append({"label": r["label"], "path": r["path"],
                        "exists": os.path.isdir(r["path"])})
    except Exception:
        return []
    return out


def build_index(force=False):
    """递归扫描所有根目录，返回 {dirs, files, by_key}（带 2 秒 TTL）。

    dirs : {目录键: 绝对路径}         目录键形如 "wildcards" / "通配符/角色"
    files: [{dir, rel, abs, key, stem}]
    by_key: {词库键: [file...]}（键 = 去扩展名相对路径）
    """
    now = time.time()
    with _INDEX_LOCK:
        if not force and _INDEX["data"] is not None and now - _INDEX["ts"] < INDEX_TTL:
            return _INDEX["data"]

    dirs, files, by_key = {}, [], {}
    seen_roots = set()   # 同一物理目录被多个根收录（txt 与 json 指向同一目录）时只扫一次
    for root in wildcard_roots():
        base = root["path"]
        if not os.path.isdir(base):
            continue
        try:
            real = os.path.realpath(base)
        except Exception:
            real = os.path.abspath(base)
        if real in seen_roots:
            continue
        seen_roots.add(real)
        label = root["label"]
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            rel_dir = os.path.relpath(dirpath, base).replace("\\", "/")
            dir_key = label if rel_dir == "." else f"{label}/{rel_dir}"
            dirs[dir_key] = dirpath
            for fn in sorted(filenames):
                if not fn.lower().endswith(_WILDCARD_EXTS):
                    continue
                rel = fn if rel_dir == "." else f"{rel_dir}/{fn}"
                item = {"dir": dir_key, "rel": rel, "name": fn,
                        "root": label, "abs": os.path.join(dirpath, fn),
                        "key": normalize_key(rel),
                        "stem": normalize_key(os.path.splitext(fn)[0])}
                files.append(item)
                by_key.setdefault(item["key"], []).append(item)

    data = {"dirs": dirs, "files": files, "by_key": by_key}
    with _INDEX_LOCK:
        _INDEX["data"] = data
        _INDEX["ts"] = now
    return data


def list_dirs():
    """wildcard_dir 下拉选项（根标签 + 各级子目录键）。

    有子目录的根**不再单独列出**（改列 `根/（整个目录）`）：
    树形下拉按 "/" 分组时，裸根与「同名分组头」会各显示一次，看着像重复；
    裸根仍可被老工作流解析（dir_files 兼容），只是不再出现在选项里。
    """
    data = build_index()
    keys = sorted(data["dirs"].keys(), key=lambda s: (_ascii_lower(s), s))
    out = []
    for k in keys:
        has_child = any(o != k and o.startswith(k + "/") for o in keys)
        if has_child:
            if k.count("/") == 0:      # 根：用「（整个目录）」占位，仍能选整个根
                out.append(k + "/" + WHOLE_DIR)
            continue                    # 中间层目录不单列，靠子项展开即可
        out.append(k)
    # 保证每个根至少有可选项（根里没有文件/子目录时也不能消失）
    roots = sorted({k.split("/", 1)[0] for k in keys}, key=lambda s: (_ascii_lower(s), s))
    have = {o.split("/", 1)[0] for o in out}
    for r in roots:
        if r not in have:
            out.append(r)
    return sorted(out, key=lambda s: (_ascii_lower(s), s))


def _norm_dir_key(dir_key):
    """目录键归一：容忍 `根/（整个目录）` 写法，历史根名与老 Impact 键都映射到现有根。

    历史根名（用户 / 插件 / 个人词库 / 内置词库）→ 当前标签（默认就是真实文件夹名）；
    老 Impact 键（`Impact/…`）→ 现有根里相对路径同名的目录（找不到则原样返回，由
    `impact_notice` 给出提示）。老工作流里存的值照样能解析，不会因为改名/空根隐藏而取不到文件。
    """
    k = (dir_key or "").rstrip("/")
    if k.endswith("/" + WHOLE_DIR):
        k = k[: -len("/" + WHOLE_DIR)]
    head, sep, tail = k.partition("/")
    try:
        cur = _dir_alias_map().get(head)
    except Exception:
        cur = None
    if cur and cur != head:
        k = cur + sep + tail
        head, sep, tail = k.partition("/")
    if _ascii_lower(head) == _IMPACT_HEAD:
        try:
            if k not in build_index()["dirs"]:
                k = _impact_resolve(tail.strip("/")) or k
        except Exception:
            pass
    return k


def _dir_rel(dir_key):
    """目录键 → 相对根目录的子路径（"通配符/char/deep" → "char/deep"）。"""
    parts = _norm_dir_key(dir_key).split("/", 1)
    return parts[1] if len(parts) > 1 else ""


def _rel_in_dir(f, dir_key):
    """文件相对某个目录键的路径（用于下拉选项显示）。"""
    d = _dir_rel(dir_key)
    if not d:
        return f["rel"]
    prefix = d + "/"
    return f["rel"][len(prefix):] if f["rel"].startswith(prefix) else f["rel"]


def list_files(dir_key):
    """wildcard_file 下拉选项：该目录下（递归）所有词库相对路径 + 整个目录。"""
    key = _norm_dir_key(dir_key)
    if not key:
        return [WHOLE_DIR]
    data = build_index()
    out = []
    for f in data["files"]:
        if f["dir"] == key or f["dir"].startswith(key + "/"):
            out.append(_rel_in_dir(f, key))
    out.sort(key=lambda s: (_ascii_lower(s), s))
    return [WHOLE_DIR] + out


def wildcard_tree():
    """「添加通配符」下拉用：所有目录与文件的相对路径（不含根标签，去重排序）。

    目录 = 文件相对路径的各级父目录；文件 = 相对路径去扩展名。与 __引用__ 语义一致：
    跨根匹配同名路径，不区分来自哪个根（引用时 _match_files 也按相对路径匹配）。
    """
    data = build_index()
    dirs, files, seen_files = set(), [], set()
    for f in data["files"]:
        rel = f["rel"]
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        parts = parent.split("/") if parent else []
        for i in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:i]))
        stem_rel = os.path.splitext(rel)[0]
        if stem_rel not in seen_files:
            seen_files.add(stem_rel)
            files.append(stem_rel)
    dirs_list = sorted(dirs, key=lambda s: (_ascii_lower(s), s))
    files.sort(key=lambda s: (_ascii_lower(s), s))
    return {"dirs": dirs_list, "files": files}


def dir_files(dir_key, rel_prefix=""):
    """某目录（递归）下的词库文件；rel_prefix 进一步限定该目录内的子路径。"""
    data = build_index()
    key = _norm_dir_key(dir_key)
    if not key:
        return []
    out = []
    for f in data["files"]:
        if f["dir"] != key and not f["dir"].startswith(key + "/"):
            continue
        rel = _rel_in_dir(f, key)
        if rel_prefix and not rel.startswith(rel_prefix.strip("/")):
            continue
        out.append(f)
    return out


# ---------------------------------------------------------------- 词库文件读取

_CONTENT = OrderedDict()
_CONTENT_LOCK = threading.RLock()
_CONTENT_BYTES = 0
_CONTENT_MAX_BYTES = 32 * 1024 * 1024   # 内容缓存按总字节 LRU（整目录两千个 txt 也不会反复重读）
_CONTENT_MAX_ITEMS = 512
# utf-8 解不了的中文词库多为 GBK/ANSI（第三方词库包常见），排在 latin-1 之前
_ENCODINGS = ("utf-8-sig", "utf-8", "gbk", "latin-1")
# 实际生效的非 UTF-8 编码：面板据此提示「按 GBK 解码」，便于排查乱码
_DECODE_HINTS = {}


def decode_hints(paths=None):
    """{相对/绝对路径: 编码}；paths 为空返回全部记录。供统计接口给面板提示。"""
    with _CONTENT_LOCK:
        if paths is None:
            return dict(_DECODE_HINTS)
        return {p: _DECODE_HINTS[p] for p in paths if p in _DECODE_HINTS}


def _content_drop(path):
    global _CONTENT_BYTES
    hit = _CONTENT.pop(path, None)
    if hit:
        _CONTENT_BYTES -= hit[2]
    _DECODE_HINTS.pop(path, None)


def _content_store(path, sig, entries, nbytes):
    global _CONTENT_BYTES
    _content_drop(path)
    _CONTENT[path] = (sig, entries, nbytes)
    _CONTENT_BYTES += nbytes
    while _CONTENT and (_CONTENT_BYTES > _CONTENT_MAX_BYTES or len(_CONTENT) > _CONTENT_MAX_ITEMS):
        old, _v = _CONTENT.popitem(last=False)   # 头部 = 最久未使用
        _CONTENT_BYTES -= _v[2]


def read_entries(path):
    """读词库文件 → [(weight, text)]；按 mtime_ns+size 缓存，改文件自动失效。"""
    try:
        st = os.stat(path)
    except Exception:
        return []
    sig = (st.st_mtime_ns, st.st_size)
    with _CONTENT_LOCK:
        hit = _CONTENT.get(path)
        if hit and hit[0] == sig:
            _CONTENT.move_to_end(path)
            return hit[1]

    lines = None
    used_enc = None
    for enc in _ENCODINGS:
        try:
            with open(path, "r", encoding=enc) as f:
                lines = f.read().splitlines()
            used_enc = enc
            break
        except UnicodeDecodeError:
            continue
        except Exception:
            return []

    entries = []
    for raw in lines or []:
        s = raw.strip()
        if not s:
            continue
        if s.startswith("#"):
            continue  # 注释行
        w = 1.0
        m = _WEIGHT_RE.match(s)
        if m:
            try:
                w = float(m.group(1))
            except ValueError:
                w = 1.0
            s = m.group(2).strip()
            if not s:
                continue
        entries.append((w, s))

    with _CONTENT_LOCK:
        _content_store(path, sig, entries, int(st.st_size) + 64 * len(entries))
        if used_enc and used_enc not in ("utf-8-sig", "utf-8"):
            _DECODE_HINTS[path] = used_enc
        else:
            _DECODE_HINTS.pop(path, None)
    return entries


def file_fingerprint(paths):
    """文件指纹（mtime_ns:size 拼接），供 fingerprint_inputs 使用。"""
    parts = []
    for p in sorted(paths):
        try:
            st = os.stat(p)
            parts.append(f"{p}:{st.st_mtime_ns}:{st.st_size}")
        except Exception:
            parts.append(f"{p}:0")
    return "|".join(parts)


# ---------------------------------------------------------------- 词库匹配

def _match_files(key):
    """把 __key__ 解析成文件清单（按优先级分层，命中即返回该层）。"""
    q = _norm_query(key)
    if not q:
        return []
    data = build_index()
    files = data["files"]

    if "*" in q:
        hits = [f for f in files
                if fnmatch.fnmatchcase(f["key"], q) or fnmatch.fnmatchcase(f["stem"], q)]
        return hits

    exact = data["by_key"].get(q)
    if exact:
        return list(exact)

    # 目录引用：__目录路径__ 命中该目录（递归）下所有词库文件，随机取一行。
    # 兼容两种写法：相对根的目录（key 前缀，key 已 ASCII 小写）与带根标签的目录（dir 键前缀）。
    dir_hits = [f for f in files
                if f["key"].startswith(q + "/")
                or _ascii_lower(f["dir"]) == q
                or _ascii_lower(f["dir"]).startswith(q + "/")]
    if dir_hits:
        return dir_hits

    stem_hits = [f for f in files if f["stem"] == q]
    if stem_hits:
        return stem_hits

    # 空格写成连字符的写法容错（"my chars" → "my-chars"）
    alt = _ascii_lower(re.sub(r"\s+", "-", q))
    if alt != q:
        exact = data["by_key"].get(alt)
        if exact:
            return list(exact)
        stem_hits = [f for f in files if f["stem"] == alt]
        if stem_hits:
            return stem_hits

    suffix = [f for f in files if f["key"].endswith("/" + q)]
    return suffix


_REF_CACHE = OrderedDict()
_REF_CACHE_MAX = 256


def ref_entries(key):
    """__key__ 的全部候选行：[(根/相对路径标签, weight, text)]。

    按「命中文件集合 + 各文件 mtime:size」缓存：批量几十条任务时不再每次重建，
    但改文件内容会让指纹变化 → 自动失效（不会拿到旧内容）。

    以 `@sel:` 开头的键是虚拟引用：直接取「词库目录 + 词库文件」选择器里的行
    （模板留空时由 effective_tokens 注入，等价手写 __文件名__）。
    """
    if isinstance(key, str) and key.startswith(_VIRTUAL_REF_PREFIX):
        dir_key, _, file_sel = key[len(_VIRTUAL_REF_PREFIX):].partition("|")
        return _file_entries_for(dir_key, file_sel or WHOLE_DIR)
    files = _match_files(key)
    if not files:
        return []
    fp = (len(files), file_fingerprint([f["abs"] for f in files]))
    ck = (_norm_query(key), fp)
    with _CONTENT_LOCK:
        hit = _REF_CACHE.get(ck)
        if hit is not None:
            _REF_CACHE.move_to_end(ck)
            return hit
    out = []
    for f in files:
        label = f"{f['root']}/{f['rel']}"
        for w, t in read_entries(f["abs"]):
            out.append((label, w, t))
    with _CONTENT_LOCK:
        _REF_CACHE[ck] = out
        while len(_REF_CACHE) > _REF_CACHE_MAX:
            _REF_CACHE.popitem(last=False)
    return out


def ref_file_count(key):
    return len(_match_files(key))


def dir_entries(dir_key, rel_prefix=""):
    """整目录虚拟词库：该目录下所有文件的行（按文件顺序）。"""
    out = []
    for f in dir_files(dir_key, rel_prefix):
        label = f"{f['root']}/{f['rel']}"
        for w, t in read_entries(f["abs"]):
            out.append((label, w, t))
    return out


# ---------------------------------------------------------------- 语法解析

def _find_brace_end(text, start):
    """从 start（指向 '{'）开始找第一个未转义的 '}'；找不到返回 -1。"""
    i = start + 1
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            i += 2
            continue
        if c == "}":
            return i
        if c == "{":
            return -1  # 不支持嵌套花括号：放弃该处，按纯文本保留
        i += 1
    return -1


def _split_unescaped(s, sep):
    parts, buf, i = [], [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            buf.append(s[i:i + 2])
            i += 2
            continue
        if s.startswith(sep, i):
            parts.append("".join(buf))
            buf = []
            i += len(sep)
            continue
        buf.append(c)
        i += 1
    parts.append("".join(buf))
    return parts


def _parse_options(s):
    """`a|2::b|c` → [(1.0,"a"), (2.0,"b"), (1.0,"c")]"""
    out = []
    for part in _split_unescaped(s, "|"):
        w = 1.0
        body = part
        m = _WEIGHT_RE.match(part)
        if m:
            try:
                w = float(m.group(1))
            except ValueError:
                w = 1.0
            body = m.group(2)
        out.append((w, body))
    return out


def _parse_brace(inner):
    """花括号内部 → token；无法识别返回 None（调用方按纯文本保留）。"""
    if "$$" in inner:
        segs = _split_unescaped(inner, "$$")
        head = segs[0].strip()
        if len(segs) >= 3:
            sep = segs[1]
            opts_src = "$$".join(segs[2:])
        else:
            sep = MULTI_SEP
            opts_src = segs[1] if len(segs) > 1 else ""
        m = _MULTI_RANGE_RE.match(head)
        if m:
            kmin, kmax = int(m.group(1)), int(m.group(2))
        else:
            try:
                kmin = kmax = int(float(head))
            except ValueError:
                return None
        if kmin < 1:
            kmin = 1
        if kmax < kmin:
            kmax = kmin
        return ("multi", kmin, kmax, sep, _parse_options(opts_src))

    m = _RANGE_RE.match(inner)
    if m:
        try:
            a = float(m.group(1))
            b = float(m.group(2))
            step = float(m.group(3)) if m.group(3) is not None else 1.0
        except ValueError:
            return None
        if step <= 0:
            step = 1.0
        if b < a:
            a, b = b, a
        dec_a = len(m.group(1).split(".")[1]) if "." in m.group(1) else 0
        dec_s = len(m.group(3).split(".")[1]) if m.group(3) and "." in m.group(3) else 0
        return ("range", a, b, step, max(dec_a, dec_s))

    return ("choice", _parse_options(inner))


def parse_template(text):
    """文本 → token 列表（带 LRU 解析缓存）。"""
    if not text:
        return []
    with _parse_cache_lock:
        hit = _parse_cache.get(text)
    if hit is not None:
        return hit

    tokens, buf, i, n = [], [], 0, len(text)

    def flush():
        if buf:
            tokens.append(("text", "".join(buf)))
            buf.clear()

    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n and text[i + 1] in _ESCAPABLE:
            buf.append(text[i + 1])
            i += 2
            continue
        if c == "{":
            j = _find_brace_end(text, i)
            if j > i:
                tok = _parse_brace(text[i + 1:j])
                if tok is not None:
                    flush()
                    tokens.append(tok)
                    i = j + 1
                    continue
            buf.append(c)
            i += 1
            continue
        if c == "_" and text.startswith("__", i):
            m = _REF_RE.match(text, i)
            if m:
                flush()
                tokens.append(("ref", m.group(1), 1))
                i = m.end()
                continue
            buf.append(c)
            i += 1
            continue
        if c.isdigit():
            # N#__key__：多行引用，数字前缀必须与 __ 一起识别
            m = _MULTI_REF_RE.match(text, i)
            if m:
                flush()
                tokens.append(("ref", m.group(3), int(m.group(1))))
                i = m.end()
                continue
        buf.append(c)
        i += 1

    flush()
    with _parse_cache_lock:
        if len(_parse_cache) > 512:
            _parse_cache.clear()
        _parse_cache[text] = tokens
    return tokens


# ---------------------------------------------------------------- 计数

class _CountCtx:
    """计数上下文：只做结构遍历，不取随机值。"""

    __slots__ = ("stack", "max_depth", "unknown")

    def __init__(self, max_depth=64):
        self.stack = []
        self.max_depth = max_depth
        self.unknown = False


def _sat_mul(a, b):
    if a is None or b is None:
        return None
    v = a * b
    return MAX_COUNT if v > MAX_COUNT else v


def _sat_add(a, b):
    if a is None or b is None:
        return None
    v = a + b
    return MAX_COUNT if v > MAX_COUNT else v


def _perm_count(n, k):
    if k < 0 or n < 0 or k > n:
        return 0
    return math.factorial(n) // math.factorial(n - k)


def _range_count(a, b, step):
    if step <= 0:
        return 1
    return int(math.floor((b - a) / step + 1e-9)) + 1


def _multi_count(n_opts, kmin, kmax):
    total = 0
    for k in range(kmin, min(kmax, n_opts) + 1):
        total = _sat_add(total, _perm_count(n_opts, k))
    return total if total > 0 else 1


def count_text(text, ctx, depth=0):
    return count_tokens(parse_template(text), ctx, depth)


def count_tokens(tokens, ctx, depth=0):
    if depth > ctx.max_depth:
        ctx.unknown = True
        return None
    total = 1
    for tok in tokens:
        kind = tok[0]
        if kind == "text":
            continue
        if kind == "choice":
            sub = 0
            for _w, raw in tok[1]:
                c = count_text(raw, ctx, depth + 1)
                if c is None:
                    return None
                sub = _sat_add(sub, c)
            total = _sat_mul(total, sub or 1)
            continue
        if kind == "multi":
            total = _sat_mul(total, _multi_count(len(tok[4]), tok[1], tok[2]))
            continue
        if kind == "range":
            total = _sat_mul(total, _range_count(tok[1], tok[2], tok[3]))
            continue
        if kind == "ref":
            key, n_sel = tok[1], tok[2]
            if key in ctx.stack:
                ctx.unknown = True
                return None
            entries = ref_entries(key)
            if not entries:
                continue
            ctx.stack.append(key)
            try:
                if n_sel > 1:
                    total = _sat_mul(total, _multi_count(len(entries), n_sel, n_sel))
                else:
                    sub = 0
                    for _label, _w, txt in entries:
                        c = count_text(txt, ctx, depth + 1)
                        if c is None:
                            return None
                        sub = _sat_add(sub, c)
                    total = _sat_mul(total, sub or 1)
            finally:
                ctx.stack.pop()
            continue
    return total


def format_count(n):
    """计数显示：精确到 1e6，超出显示 >1e6；未知显示「无法精确统计」。"""
    if n is None:
        return "无法精确统计"
    if n > 10 ** 6:
        return ">1e6"
    return f"{n:,}"


# ---------------------------------------------------------------- 展开上下文

class Ctx(object):
    """一次展开的上下文。level=0 表示节点模板本身，level≥1 表示词库行内容。"""

    __slots__ = ("mode", "rng", "store", "state_key", "scope_all", "line_index",
                 "max_depth", "overrides", "point", "depth_exceeded", "stack",
                 "picked", "missing", "empty", "truncated", "tpl_bucket", "line_id")

    def __init__(self, mode="random", seed=0, store=None, state_key=0,
                 scope_all=False, line_index=1, max_depth=64,
                 overrides=None, task_index=0, tpl_bucket="tpl"):
        self.mode = mode                       # random | seq | fixed
        self.state_key = int(state_key or 0)
        mix = (int(seed or 0) * 1000003) ^ (int(task_index) * 7919) ^ self.state_key
        self.rng = random.Random(mix & 0xFFFFFFFF)
        self.store = store
        self.scope_all = bool(scope_all)
        self.line_index = max(1, int(line_index or 1))
        self.max_depth = max(1, int(max_depth or 64))
        self.overrides = overrides or {}
        self.point = 0
        self.depth_exceeded = False
        self.stack = []
        self.picked = []
        self.missing = set()
        self.empty = set()      # 文件存在但没有有效行（与 missing 区分，提示不同）
        self.truncated = False
        self.tpl_bucket = tpl_bucket
        self.line_id = 0        # 每展开一行词库 +1，用于给嵌套结构点生成互不冲突的游标键

    # -- 结构点编号（仅 level 0 参与批量组合枚举 / 覆盖）
    def next_point(self, level, kind, card):
        if level != 0:
            return None
        p = self.point
        self.point += 1
        return p

    # -- 顺序游标
    def seq_take(self, bucket, n):
        if n <= 0:
            return 0
        if self.store is None or self.mode != "seq":
            return self.rng.randrange(n)
        key = f"{self.state_key}:{bucket}"
        cur = self.store.get_seq(key)
        idx = cur % n
        self.store.bump_seq(key, 1)
        return idx

    def weighted_index(self, weights, n):
        if n <= 0:
            return 0
        if not weights:
            return self.rng.randrange(n)
        total = sum(max(0.0, w) for w in weights)
        if total <= 0:
            return self.rng.randrange(n)
        r = self.rng.random() * total
        acc = 0.0
        for i, w in enumerate(weights):
            acc += max(0.0, w)
            if r < acc:
                return i
        return n - 1

    def weighted_indices(self, weights, n, k):
        """加权不放回抽 k 个下标（保持抽取顺序）。"""
        k = min(k, n)
        pool = list(range(n))
        wpool = [max(0.0, w) for w in weights] if weights else [1.0] * n
        out = []
        for _ in range(k):
            total = sum(w for w in wpool)
            if total <= 0:
                i = self.rng.randrange(len(pool))
            else:
                r = self.rng.random() * total
                acc = 0.0
                i = len(pool) - 1
                for j, w in enumerate(wpool):
                    acc += w
                    if r < acc:
                        i = j
                        break
            out.append(pool.pop(i))
            wpool.pop(i)
        return out


def _resolve_index(ctx, point, n, kind, weights=None, bucket=None, fixed_index=None,
                   force_seq=False):
    """统一的结构点取值：overrides > 固定 > 顺序 > 随机。

    force_seq=True（词库行取值）：不论 sequence_scope 都走顺序游标——
    「仅词库行」作用域下，按顺序推进的正是词库行本身。
    """
    if n <= 0:
        return 0
    if point is not None and point in ctx.overrides:
        try:
            return int(ctx.overrides[point]) % n
        except (TypeError, ValueError):
            return 0
    if ctx.mode == "fixed":
        if fixed_index is not None:
            return fixed_index % n
        return 0
    if ctx.mode == "seq" and bucket and (force_seq or ctx.scope_all):
        return ctx.seq_take(bucket, n)
    return ctx.weighted_index(weights, n)


def _struct_bucket(ctx, prefix, point, ti):
    """结构点的顺序游标键。

    level 0 的结构点有稳定序号（point），直接用它；
    词库行内的嵌套结构点没有序号（point=None），必须带上「第几行 + 第几个 token」，
    否则同一模板里所有嵌套分支会共用一个游标、互相拉扯。
    """
    if point is not None:
        return f"{ctx.tpl_bucket}:{prefix}{point}"
    return f"{ctx.tpl_bucket}:L{ctx.line_id}:{prefix}{ti}"


def expand_tokens(tokens, ctx, depth=0, level=0):
    out = []
    for ti, tok in enumerate(tokens):
        kind = tok[0]
        if kind == "text":
            out.append(tok[1])
            continue

        if depth > ctx.max_depth:
            ctx.depth_exceeded = True
            out.append(_token_literal(tok))
            continue

        if kind == "choice":
            opts = tok[1]
            weights = [w for w, _ in opts]
            point = ctx.next_point(level, "choice", len(opts))
            idx = _resolve_index(ctx, point, len(opts), "choice", weights,
                                 bucket=_struct_bucket(ctx, "c", point, ti), fixed_index=0)
            out.append(expand_text(opts[idx][1], ctx, depth + 1, level + 1))
            continue

        if kind == "multi":
            kmin, kmax, sep, opts = tok[1], tok[2], tok[3], tok[4]
            k = kmin if kmin == kmax else ctx.rng.randint(kmin, kmax)
            point = ctx.next_point(level, "multi", _multi_count(len(opts), kmin, kmax))
            n_comb = _multi_count(len(opts), kmin, kmax)
            comb_idx = None
            if point is not None and point in ctx.overrides:
                try:
                    comb_idx = int(ctx.overrides[point]) % max(1, n_comb)
                except (TypeError, ValueError):
                    comb_idx = 0
            if comb_idx is not None:
                k_fix, picks = _unrank_multi(len(opts), kmin, kmax, comb_idx)
                k = k_fix
            elif ctx.mode == "fixed":
                picks = list(range(min(k, len(opts))))
            elif ctx.mode == "seq" and ctx.scope_all:
                base = ctx.seq_take(_struct_bucket(ctx, "m", point, ti), len(opts))
                picks = [(base + j) % len(opts) for j in range(min(k, len(opts)))]
            else:
                picks = ctx.weighted_indices([w for w, _ in opts], len(opts), k)
            out.append(sep.join(expand_text(opts[i][1], ctx, depth + 1, level + 1) for i in picks))
            continue

        if kind == "range":
            a, b, step, dec = tok[1], tok[2], tok[3], tok[4]
            n_vals = _range_count(a, b, step)
            point = ctx.next_point(level, "range", n_vals)
            if point is not None and point in ctx.overrides:
                try:
                    idx = int(ctx.overrides[point]) % n_vals
                except (TypeError, ValueError):
                    idx = 0
            elif ctx.mode == "fixed":
                idx = (ctx.line_index - 1) % n_vals
            elif ctx.mode == "seq" and ctx.scope_all:
                idx = ctx.seq_take(_struct_bucket(ctx, "r", point, ti), n_vals)
            else:
                idx = ctx.rng.randrange(n_vals)
            val = a + idx * step
            out.append(f"{val:.{dec}f}" if dec else str(int(round(val))))
            continue

        if kind == "ref":
            out.append(_expand_ref(tok[1], tok[2], ctx, depth, level))
            continue

    return "".join(out)


def _token_literal(tok):
    kind = tok[0]
    if kind == "choice":
        return "{" + "|".join(raw for _w, raw in tok[1]) + "}"
    if kind == "multi":
        return "{" + str(tok[1]) + "$$" + "|".join(raw for _w, raw in tok[4]) + "}"
    if kind == "range":
        return "{" + str(tok[1]) + "-" + str(tok[2]) + "}"
    if kind == "ref":
        return ("%d#" % tok[2] if tok[2] > 1 else "") + "__" + tok[1] + "__"
    return ""


def _expand_ref(key, n_sel, ctx, depth, level):
    virt = isinstance(key, str) and key.startswith(_VIRTUAL_REF_PREFIX)
    if not virt:
        files = _match_files(key)
        if not files:
            ctx.missing.add(key)          # 压根没找到这个词库
            return f"__{key}__"
    entries = ref_entries(key)
    if not entries:
        if not virt:                      # 虚拟引用无内容时输出空串，别把内部键写进提示词
            ctx.empty.add(key)            # 文件在，但全是空行/注释
            return f"__{key}__"
        return ""
    if key in ctx.stack:
        ctx.truncated = True
        return "" if virt else f"__{key}__"
    if depth >= ctx.max_depth:
        ctx.depth_exceeded = True
        return "" if virt else f"__{key}__"

    ctx.stack.append(key)
    try:
        n = len(entries)
        weights = [w for _l, w, _t in entries]
        if n_sel <= 1:
            point = ctx.next_point(level, "ref", n)
            idx = _resolve_index(ctx, point, n, "ref", weights,
                                 bucket=f"wc:{_norm_query(key)}",
                                 fixed_index=ctx.line_index - 1, force_seq=True)
            label, _w, txt = entries[idx]
            ctx.picked.append((label, txt))
            ctx.line_id += 1     # 新的一行：其内部嵌套结构点必须有独立游标键
            return expand_text(txt, ctx, depth + 1, level + 1)

        point = ctx.next_point(level, "ref", _multi_count(n, n_sel, n_sel))
        combo = None
        if point is not None and point in ctx.overrides:
            try:
                combo = int(ctx.overrides[point]) % max(1, _multi_count(n, n_sel, n_sel))
            except (TypeError, ValueError):
                combo = 0
        if combo is not None:
            _k, picks = _unrank_multi(n, n_sel, n_sel, combo)
        elif ctx.mode == "fixed":
            picks = [(ctx.line_index - 1 + j) % n for j in range(min(n_sel, n))]
        elif ctx.mode == "seq" and ctx.scope_all:
            base = ctx.seq_take(f"wc:{_norm_query(key)}:multi", n)
            picks = [(base + j) % n for j in range(min(n_sel, n))]
        else:
            picks = ctx.weighted_indices(weights, n, n_sel)
        parts = []
        for i in picks:
            label, _w, txt = entries[i]
            ctx.picked.append((label, txt))
            ctx.line_id += 1
            parts.append(expand_text(txt, ctx, depth + 1, level + 1))
        return MULTI_SEP.join(parts)
    finally:
        ctx.stack.pop()


def _unrank_multi(n_opts, kmin, kmax, idx):
    """多选组合下标 → (k, 选中的下标序列)，顺序致密排列（按 k 分组后字典序）。"""
    acc = 0
    for k in range(kmin, min(kmax, n_opts) + 1):
        cnt = _perm_count(n_opts, k)
        if idx < acc + cnt:
            return k, _unrank_perm(n_opts, k, idx - acc)
        acc += cnt
    k = min(kmax, n_opts)
    return k, _unrank_perm(n_opts, k, max(0, _perm_count(n_opts, k) - 1))


def _unrank_perm(n, k, idx):
    pool = list(range(n))
    out = []
    for pos in range(k):
        block = _perm_count(n - pos - 1, k - pos - 1) or 1
        ci = idx // block
        idx %= block
        if ci >= len(pool):
            ci = len(pool) - 1
        out.append(pool.pop(ci))
    return out


def expand_text(text, ctx, depth=0, level=0):
    return expand_tokens(parse_template(text), ctx, depth, level)


# ---------------------------------------------------------------- 批量结构点

def collect_point_cards(tokens, level=0):
    """顶层结构点基数列表（按遍历顺序）；只递归本层 token，不深入词库行。"""
    cards = []
    for tok in tokens:
        kind = tok[0]
        if kind == "choice":
            cards.append(len(tok[1]) or 1)
        elif kind == "multi":
            cards.append(max(1, _multi_count(len(tok[4]), tok[1], tok[2])))
        elif kind == "range":
            cards.append(max(1, _range_count(tok[1], tok[2], tok[3])))
        elif kind == "ref":
            entries = ref_entries(tok[1])
            n = len(entries)
            cards.append(max(1, _multi_count(n, tok[2], tok[2])) if tok[2] > 1 else max(1, n))
    return cards


def first_ref_point(tokens):
    """顶层第一个词库引用：返回 (结构点序号, 行数)。"""
    point = 0
    for tok in tokens:
        kind = tok[0]
        if kind == "text":
            continue
        if kind == "ref":
            n = len(ref_entries(tok[1]))
            return point, n
        point += 1
    return None, 0


def effective_tokens(template, wildcard_dir="", wildcard_file=WHOLE_DIR):
    """模板 tokens；模板**留空**且已选词库目录时，隐式引用所选词库。

    理由：节点同时提供了「词库目录 / 词库文件」下拉，用户留空模板就是「只输出词库内容」的
    自然写法；不这样处理时 全部(批量)/顺序/固定 全都无从取值（反而输出空串）。
    模板非空时行为完全不变（仍要求手写 __文件名__）。
    """
    tpl = template or ""
    toks = parse_template(tpl)
    if tpl:  # 只有「完全空」才隐式引用；空格也算用户写了内容（保持原样输出）
        return toks
    d = str(wildcard_dir or "").strip()
    if not d:
        return toks
    sel = str(wildcard_file or "").strip() or WHOLE_DIR
    return [("ref", _VIRTUAL_REF_PREFIX + f"{d}|{sel}", 1)]


def digits_for(index, cards):
    """混合进制解码：index → 每个结构点的取值下标。"""
    out = []
    rest = index
    for c in reversed(cards):
        c = max(1, c)
        out.append(rest % c)
        rest //= c
    out.reverse()
    return out


def _saturate(v):
    return MAX_COUNT if v > MAX_COUNT else v


def plan_product(cards):
    total = 1
    for c in cards:
        total = _saturate(total * max(1, c))
    return total


# ---------------------------------------------------------------- LoRA

def lora_names():
    """全部 LoRA（相对路径，ComfyUI 自带递归缓存，不自己 walk）。"""
    try:
        return list(folder_paths.get_filename_list("loras") or [])
    except Exception:
        return []


def lora_dirs():
    names = lora_names()
    out = set()
    for n in names:
        p = n.replace("\\", "/")
        if "/" in p:
            out.add(p.rsplit("/", 1)[0])
    return sorted(out, key=lambda s: (_ascii_lower(s), s))


def lora_names_in(dir_name):
    if not dir_name:
        return sorted(lora_names(), key=lambda s: (_ascii_lower(s), s))
    prefix = dir_name.replace("\\", "/").rstrip("/") + "/"
    out = [n for n in lora_names() if n.replace("\\", "/").startswith(prefix)]
    return sorted(out, key=lambda s: (_ascii_lower(s), s))


def _lora_candidates(dir_name):
    """目录（含子目录）下的 LoRA。"""
    if not dir_name:
        return list(lora_names())
    prefix = dir_name.replace("\\", "/").rstrip("/") + "/"
    return [n for n in lora_names() if n.replace("\\", "/").startswith(prefix)]


# ---------------------------------------------------------------- LoRA 触发词 sidecar
# 支持的同类文件（优先级从高到低）：
#   <名>.trigger.txt  >  <名>.metadata.json / <名>.civitai.info / <名>.json  >  <名>.txt
# 结构化字段：civitai.trainedWords、顶层 trainedWords、activation text / activationText /
# activation_text、description 里明确标注的触发词段落（最后兜底）。
# ⚠ tags / civitai.model.tags 一律不当触发词（Civitai tags 是 tool/moss/style 之类的
# 模型属性标签，塞进提示词只会污染）——这是红线，别加回兜底。
_LORA_META_EXTS = (".metadata.json", ".civitai.info", ".json")
_META_CACHE = {}
_META_CACHE_CAP = 512
_META_WORD_KEYS = ("trainedWords", "activation text", "activationText", "activation_text")
# description 兜底：只捞「触发词：xxx」这类明确段落，避免把整段介绍塞进提示词
_DESC_TRIGGER_RE = re.compile(
    r"(?:trigger\s*words?|activation\s*words?|触发词|触发提示词)\s*[:：]\s*([^\n\r]+)", re.I)


def lora_roots():
    """folder_paths 里登记的 loras 搜索根（按注册顺序）。"""
    try:
        return list(folder_paths.folder_names_and_paths.get("loras", ([], set()))[0])
    except Exception:
        return []


_LORA_META_EXAMPLE_TXT = """\
# LoRA 元数据镜像根（**一般不需要**，先看下面）
#
# 一行一个路径；# 开头是注释；空行忽略。支持绝对路径 / UNC / %环境变量%。
#
# 绝大多数情况 sidecar 就在模型同一个目录里（<名>.metadata.json / .civitai.info /
# .trigger.txt / <名>.txt），插件直接按模型的真实路径去找，**不需要本文件**。
# 只有当元数据与模型分处两地（例如下载器把 .metadata.json 存到另一棵树）时，
# 才把「元数据那棵树的根」写在这里，插件会按 LoRA 的相对路径去对应位置找。
#
# 例子（把前面的 # 去掉就能用）：
# D:\\civitai_meta
# \\\\NAS\\share\\lora_meta
"""


def _ensure_lora_meta_example():
    """首次读取时生成 lora_meta_roots.example.txt（只生成示例，不自动创建真实配置）。"""
    path = os.path.join(USER_DATA_DIR, "lora_meta_roots.example.txt")
    try:
        if os.path.exists(path):
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(_LORA_META_EXAMPLE_TXT)
    except Exception:
        pass


_META_ROOTS_CACHE = {"key": None, "roots": []}


def lora_meta_roots():
    """额外的「元数据镜像根」：user/0DAYE/lora_meta_roots.txt，一行一个路径（# 注释）。

    只在「元数据不和模型放一起」时才需要：默认情况下 sidecar（<名>.metadata.json、
    .civitai.info、.trigger.txt、<名>.txt）就在模型同目录，插件按 lora_real_path() 的
    真实路径直接读（lora_meta_roots.txt 不存在时返回空列表，行为不变）。
    若下载器把 sidecar 存到了另一棵结构相同的目录树里，把「那棵树的根」写进本文件，
    就能按 LoRA 的相对路径在镜像树里找到。
    按 (mtime, size) 缓存，避免批量执行时反复读盘。
    """
    path = os.path.join(USER_DATA_DIR, "lora_meta_roots.txt")
    try:
        st = os.stat(path)
        key = (path, int(st.st_mtime), st.st_size)
    except OSError:
        _ensure_lora_meta_example()
        return []
    if _META_ROOTS_CACHE["key"] == key:
        return list(_META_ROOTS_CACHE["roots"])
    out = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                p = _resolve_root_path(s)
                if p and os.path.isdir(p) and p not in out:
                    out.append(p)
    except Exception:
        out = []
    _META_ROOTS_CACHE["key"] = key
    _META_ROOTS_CACHE["roots"] = out
    return list(out)


def lora_real_path(name):
    """LoRA 的真实磁盘路径（绝对路径直接用；否则按清单解析后逐个根去找）。"""
    raw = (name or "").strip()
    if raw and os.path.isabs(raw) and os.path.isfile(raw):
        return raw
    resolved = resolve_lora_name(raw)
    rel = resolved.replace("\\", "/").lstrip("/")
    for root in lora_roots():
        p = os.path.join(root, rel)
        if os.path.isfile(p):
            return p
    try:
        return folder_paths.get_full_path("loras", resolved) or ""
    except Exception:
        return ""


def _lora_bases(name):
    """可能放着同名 sidecar 的「去扩展名路径」列表（去重保序）。

    覆盖三种写法：绝对路径 / 清单里的相对路径（省略扩展名也算）/ 各搜索根 + 元数据镜像根。
    """
    raw = (name or "").strip()
    out = []
    if raw and os.path.isabs(raw):
        out.append(os.path.splitext(raw.replace("\\", "/"))[0])
    rel = os.path.splitext(resolve_lora_name(raw).replace("\\", "/").lstrip("/"))[0]
    for root in lora_roots() + lora_meta_roots():
        b = os.path.join(root, rel)
        if b not in out:
            out.append(b)
    return out


def _cached_file(path, reader):
    """按 (mtime, size) 缓存读盘结果：文件改了自动重读，坏文件不缓存成异常。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, int(st.st_mtime), st.st_size)
    if key in _META_CACHE:
        return _META_CACHE[key]
    try:
        val = reader(path)
    except Exception:
        val = None
    if len(_META_CACHE) > _META_CACHE_CAP:
        _META_CACHE.clear()
    _META_CACHE[key] = val
    return val


def _read_trigger_txt(path):
    return [t for _w, t in read_entries(path)]


def _as_words(v):
    """字符串（按 , ， ; ； 换行切）或列表 → 触发词列表。"""
    if isinstance(v, str):
        return [t.strip() for t in re.split(r"[,，;；\r\n]+", v) if t.strip()]
    if isinstance(v, list):
        out = []
        for it in v:
            if isinstance(it, str) and it.strip():
                out.append(it.strip())
            elif isinstance(it, dict):
                s = str(it.get("name") or it.get("word") or "").strip()
                if s:
                    out.append(s)
        return out
    return []


def _meta_field(obj, key):
    """在 JSON 里按字段名找值（大小写/下划线/空格/连字符归一，深度 3 以内）。

    dict 与 list 都会下钻：Civitai API 原始结构把 trainedWords 放在
    modelVersions[]（列表里的 dict）里，只走 dict 会漏掉。
    """
    want = re.sub(r"[\s_\-]+", "", str(key)).lower()
    hit = []

    def walk(o, depth):
        if hit or depth > 3:
            return
        if isinstance(o, list):
            for v in o:
                if hit:
                    return
                if isinstance(v, (dict, list)):
                    walk(v, depth + 1)
            return
        if not isinstance(o, dict):
            return
        for k, v in o.items():
            if re.sub(r"[\s_\-]+", "", str(k)).lower() == want:
                hit.append(v)
                return
            if isinstance(v, (dict, list)):
                walk(v, depth + 1)

    walk(obj, 0)
    return hit[0] if hit else None


def _desc_words(text):
    """description 兜底：只认「触发词：…」明确标注的那一段，限量 8 条、每条≤60 字。"""
    if not isinstance(text, str) or not text:
        return []
    plain = re.sub(r"<[^>]+>", "\n", text)
    plain = re.sub(r"&[a-zA-Z]+;", " ", plain)
    out = []
    for m in _DESC_TRIGGER_RE.finditer(plain):
        for t in re.split(r"[,，;；]+", m.group(1)):
            t = t.strip(" .·-—、:：")
            if t and len(t) <= 60:
                out.append(t)
        if out:
            break
    return out[:8]


def _meta_words_from_obj(obj):
    """JSON 对象 → (触发词, 命中的字段名)。

    **只认明确的「训练/激活词」字段，绝不从 tags 取词**：Civitai 的 tags 是
    模型属性标签（tool/moss/small/style…），不是提示词里该出现的触发词，
    「只有 tags 的 LoRA 本来不需要触发词也能生效」——把它们塞进提示词只会污染。
    description 只在出现「触发词：/Trigger words:」这类**显式标注**时才取那一小段。
    """
    if not isinstance(obj, dict):
        return [], ""
    for key in _META_WORD_KEYS:
        words = _as_words(_meta_field(obj, key))
        if words:
            return words, key
    for key in ("description", "modelDescription", "notes"):
        words = _desc_words(_meta_field(obj, key))
        if words:
            return words, key + "(触发词段落)"
    return [], ""


def _read_meta(path):
    """读一个元数据文件 → (触发词, 字段, 提示)。坏文件/无字段不抛异常。"""
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            obj = json.load(f)
    except Exception:
        return [], "", f"{os.path.basename(path)} 解析失败，已跳过"
    words, field = _meta_words_from_obj(obj)
    if not words:
        return [], "", f"{os.path.basename(path)} 里没有可读的触发词字段，已跳过"
    return words, field, ""


def lora_trigger_words(name):
    """一个 LoRA 的触发词 → {words, source, field, note}。

    优先级：<名>.trigger.txt > 结构化元数据（metadata.json / civitai.info / json）> <名>.txt。
    同一 LoRA 只取第一个命中的来源（避免 metadata 与 txt 重复同一个词）。
    """
    bases = _lora_bases(name)
    for b in bases:
        p = b + ".trigger.txt"
        if os.path.isfile(p):
            words = _cached_file(p, _read_trigger_txt) or []
            if words:
                return {"words": words, "source": "trigger.txt", "field": "", "note": ""}
    note = ""
    for b in bases:
        for ext in _LORA_META_EXTS:
            p = b + ext
            if not os.path.isfile(p):
                continue
            got = _cached_file(p, _read_meta)
            if not got:
                continue
            words, field, err = got
            if words:
                return {"words": words, "source": os.path.basename(p), "field": field, "note": ""}
            note = note or err
    for b in bases:
        p = b + ".txt"
        if os.path.isfile(p):
            words = _cached_file(p, _read_trigger_txt) or []
            if words:
                return {"words": words, "source": "txt", "field": "", "note": note}
    return {"words": [], "source": "", "field": "", "note": note}


def lora_sidecar_trigger(name):
    """兼容旧接口：触发词拼成一个字符串（, 分隔）。"""
    return ", ".join(lora_trigger_words(name)["words"])


def _lora_rng(seed, state_key, index, offset):
    digest = hashlib.sha256(
        f"{int(seed)}|{int(state_key)}|{int(index)}|lora|{int(offset)}".encode("utf-8")
    ).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _parse_weight_list(text):
    out = []
    for part in re.split(r"[,，\s]+", text or ""):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(float(part))
        except ValueError:
            continue
    return out


# 自定义 LoRA 列表：一项一个，写成 `名字` 或 `名字:权重`，用逗号/中文逗号/分号/换行分隔。
# 名字与「LoRA 名称」下拉同源（可带子目录与 .safetensors 后缀），执行时按原样去找。
_CUSTOM_LORA_SEP_RE = re.compile(r"[,，;；\r\n]+")


def _split_custom_lora_item(item):
    """'名字:权重' → (名字, 权重)；尾部不是数字就整体当名字（权重 None = 按权重模式取）。"""
    s = (item or "").strip()
    if not s:
        return "", None
    head, sep, tail = s.rpartition(":")
    if sep and head.strip():
        try:
            return head.strip(), float(tail.strip())
        except ValueError:
            pass
    return s, None


def _normalize_lora_key(name):
    """LoRA 名字归一：正斜杠、去首尾斜杠、ASCII 小写（去重与清单比对共用）。"""
    return _ascii_lower((name or "").replace("\\", "/").strip().strip("/"))


def _lora_stem(name):
    """归一后的名字去扩展名（仍是相对路径）。"""
    return os.path.splitext(_normalize_lora_key(name))[0]


def _lora_base(name):
    """归一后的名字只留文件名主干（去子目录、去扩展名）。"""
    return _lora_stem(name).rsplit("/", 1)[-1]


_resolve_cache = {}
_lora_index_cache = {}


def _lora_list_key(names):
    """整份清单的内容指纹：中间项增删/改名也会失效，不只看数量与首尾。"""
    raw = "\0".join(str(n) for n in names).encode("utf-8", "surrogatepass")
    return len(names), hashlib.sha1(raw).hexdigest()


def _lora_index(names=None):
    """LoRA 清单的三种索引（归一全名 / 去扩展名 / 只留文件名），按完整清单内容缓存。"""
    global _lora_index_cache
    names = lora_names() if names is None else list(names)
    key = _lora_list_key(names)
    if _lora_index_cache.get("key") == key:
        return _lora_index_cache
    by_key, by_stem, by_base = {}, {}, {}
    for n in names:
        by_key.setdefault(_normalize_lora_key(n), n)
        by_stem.setdefault(_lora_stem(n), []).append(n)
        by_base.setdefault(_lora_base(n), []).append(n)
    # 整体原子替换（单次赋值）：并发下别的线程要么看到旧索引要么看到新索引，
    # 不会读到「key 是新的、by_key 还是旧的」的混合状态
    _lora_index_cache = {"key": key, "by_key": by_key,
                         "by_stem": by_stem, "by_base": by_base}
    return _lora_index_cache


def resolve_lora_name(name):
    """用户写的 LoRA 名字 → LoRA 清单里的真实条目（找不到就原样返回）。

    依次匹配：原样 → 归一后（斜杠/大小写）→ 归一后去扩展名（写相对路径但省略 .safetensors）
    → 只写文件名（去子目录去扩展名，且必须唯一命中才认）。
    触发词 sidecar 与「是否在清单里」都走它，所以自定义列表里三种写法行为一致：
    完整路径 / 省略扩展名 / 只写文件名。
    """
    raw = (name or "").strip()
    names = lora_names()
    if not names or not raw:
        return raw
    if raw in names:
        return raw
    idx = _lora_index(names)
    ck = (idx["key"], raw)
    hit = _resolve_cache.get(ck)
    if hit is not None:
        return hit
    key = _normalize_lora_key(raw)
    out = raw
    by_key = idx["by_key"]
    if key in by_key:
        out = by_key[key]
    elif _lora_stem(raw):
        hits = idx["by_stem"].get(_lora_stem(raw)) or []
        if len(hits) == 1:
            out = hits[0]
        elif "/" not in key:
            # 只写文件名（没有路径）时才允许退到「同名文件」；写了路径就不猜，避免指错目录
            hits = idx["by_base"].get(_lora_base(raw)) or []
            if len(hits) == 1:
                out = hits[0]
    if len(_resolve_cache) > 4096:
        _resolve_cache.clear()
    _resolve_cache[ck] = out
    return out


def _parse_custom_loras(text):
    """自定义 LoRA 列表 → [(名字, 权重或 None)]；按名字去重并保持书写顺序。"""
    out, seen = [], set()
    for part in _CUSTOM_LORA_SEP_RE.split(text or ""):
        name, w = _split_custom_lora_item(part)
        if not name:
            continue
        key = _normalize_lora_key(name)
        if key in seen:
            continue
        seen.add(key)
        out.append((name, w))
    return out


def custom_lora_unknown(items):
    """自定义列表里不在 LoRA 清单中的名字（保持原写法；清单为空时不判定，避免全报）。

    「在不在清单里」用 resolve_lora_name 判定，所以省略扩展名 / 只写文件名也算命中。
    """
    names = lora_names()
    if not names:
        return []
    return [name for name, _w in items if resolve_lora_name(name) not in names]


def _round2(v):
    return round(float(v) + 1e-9, 2)


def plan_lora(mode, dir_name, fixed_name, count, count_mode, count_min, count_max,
              weight_mode, weight, weight_min, weight_max, weights_text,
              jitter, seed, state_key, index, offset=0, store=None, custom_text=""):
    """单条任务的 LoRA 计划 → [(name, weight)]；mode=不使用 返回 []。

    mode=自定义列表 时只看 custom_text：数量模式=固定 按顺序取前 N 个，
    数量模式=范围随机 随机取 N 个不重复；列表里写死的 `名字:权重` 优先于权重模式。
    """
    if not mode or mode == "不使用":
        return []

    if count_mode == "范围随机":
        lo = max(1, min(int(count_min or 1), int(count_max or 1)))
        hi = max(lo, int(count_max or lo))
        rng_c = _lora_rng(seed, state_key, index, offset + 999)
        n = rng_c.randint(lo, hi)
    else:
        n = int(count or 1)
    n = max(1, min(10, n))

    rng = _lora_rng(seed, state_key, index, offset)
    picked = []  # [(名字, 列表里写死的权重或 None)]
    if mode == "自定义列表":
        items = _parse_custom_loras(custom_text)
        if not items:
            return []   # 列表为空 = 不挂 LoRA
        k = min(n, len(items))
        if count_mode == "范围随机":
            picked = [items[i] for i in rng.sample(range(len(items)), k)]
        else:
            picked = items[:k]
    elif mode == "固定":
        if fixed_name:
            picked = [(fixed_name, None)]
    elif mode == "目录轮转":
        cands = _lora_candidates(dir_name)
        if cands:
            if store is not None:
                key = f"{int(state_key)}:lora:{dir_name or '.'}"
                cur = store.get_seq(key, kind="lora_seq")
                picked = [(cands[(cur + j) % len(cands)], None) for j in range(min(n, len(cands)))]
                store.bump_seq(key, 1, kind="lora_seq")
            else:
                picked = [(cands[j % len(cands)], None) for j in range(min(n, len(cands)))]
    else:  # 目录随机 / 目录批量
        cands = _lora_candidates(dir_name)
        if cands:
            if mode == "目录批量":
                # 整批共用同一组（不含 task_index）→ 一个批次内 LoRA 一致
                brng = _lora_rng(seed, state_key, 0, offset)
                k = min(n, len(cands))
                picked = [(cands[i], None) for i in sorted(brng.sample(range(len(cands)), k))]
            else:
                k = min(n, len(cands))
                picked = [(cands[i], None) for i in rng.sample(range(len(cands)), k)]

    if not picked:
        return []

    wl = _parse_weight_list(weights_text)
    out = []
    for j, (name, listed_w) in enumerate(picked):
        if listed_w is not None:
            w = float(listed_w)          # 自定义列表里写死的权重优先
        elif weight_mode == "范围随机":
            lo, hi = float(weight_min), float(weight_max)
            if hi < lo:
                lo, hi = hi, lo
            w = lo + (hi - lo) * rng.random()
        elif weight_mode == "多权重列表" and wl:
            w = wl[j % len(wl)]
        else:
            w = float(weight)
        if jitter:
            w += rng.uniform(-abs(float(jitter)), abs(float(jitter)))
        out.append((name, _round2(max(0.0, min(2.0, w)))))
    return out


def lora_tag(name, weight, clip_weight=-1.0):
    """单个 LoRA 标签：<lora:文件名:w> / <lora:文件名:w:clip>。

    名称只写文件名（去目录、去模型扩展名）：这是 Civitai / A1111 的通行写法
    （LoraManager 的 legacy 默认格式同款），下游按名字找文件的解析器（LoraManager
    文本加载器、LoRA Syntax → Path 等）都支持按文件名解析；反过来把子目录写进标签
    会随提示词进入图片元数据，暴露本地存放结构，Civitai 也匹配不到资源。
    需要精确路径的场景请直接用 LoRA 加载器节点，本节点只产出文本标签。"""
    nm = os.path.basename((name or "").replace("\\", "/"))
    if nm.lower().endswith((".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".sft")):
        nm = os.path.splitext(nm)[0]
    if not nm:
        return ""
    w = _round2(max(0.0, min(2.0, float(weight))))
    try:
        cw = float(clip_weight)
    except (TypeError, ValueError):
        cw = -1.0
    if cw >= 0:
        return f"<lora:{nm}:{w}:{_round2(max(0.0, min(2.0, cw)))}>"
    return f"<lora:{nm}:{w}>"


# 正文里已经写好的 <lora:名字:权重[:clip]> 标签（用户手写 / 别的节点拼进来的）
_INLINE_LORA_RE = re.compile(
    r"<\s*lora\s*:\s*([^<>:]+?)\s*:\s*(-?\d+(?:\.\d+)?)\s*(?::\s*(-?\d+(?:\.\d+)?)\s*)?>",
    re.I)


def split_lora_tags(text):
    """把正文里的 <lora:…> 标签摘出来 → (去掉标签的正文, [标签原文…])。

    标签统一收到提示词末尾（与 LoraManager 一致），所以中间/句首的一律先摘掉；
    摘完留下的接缝空白由 collapse_spaces 收口。
    """
    src = text or ""
    out, tags, pos = [], [], 0
    for m in _INLINE_LORA_RE.finditer(src):
        out.append(src[pos:m.start()])
        tags.append(m.group(0).strip())
        pos = m.end()
    if not tags:
        return src, []
    out.append(src[pos:])
    return "".join(out), tags


def lora_tag_name(tag):
    """<lora:名字:权重> → 归一后的名字（标签去重用）。"""
    m = _INLINE_LORA_RE.match((tag or "").strip())
    return _normalize_lora_key(m.group(1) if m else tag)


def collapse_spaces(text):
    """连续空格/制表符收成一个（不动换行：「每 LoRA 一行」的排版要保留）。"""
    return re.sub(r"[ \t]{2,}", " ", text or "")


def _seam_join(left, right, sep):
    """按 sep 拼接两段：接缝处已有空白不再叠加（避免出现双空格）。"""
    l = (left or "").rstrip()
    r = (right or "").lstrip()
    if not l:
        return right or ""
    if not r:
        return l
    return f"{l}{sep}{r}"


# ---------------------------------------------------------------- 状态持久化

class StateStore(object):
    """轮转/上次取值/批次状态的持久化容器（tmp + os.replace 原子写）。

    容量控制是真 LRU（OrderedDict）：读命中与写入都把该键 move_to_end，
    淘汰只从头部（最久未使用）删，且保护本次刚写入的键。
    读命中只改内存顺序、不置脏标记 —— 不会因为「读一下」就整文件重写。
    """

    def __init__(self, path=None):
        self.path = path or _STATE_FILE
        self._lock = threading.RLock()
        self.data = {"seq": OrderedDict(), "lora_seq": OrderedDict(),
                     "last": OrderedDict(), "batch": OrderedDict()}
        self._dirty = False
        self.load()

    # -- 读写
    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            return
        except Exception as e:
            # 文件损坏（非法 JSON / 半截写入）：先备份再以空状态启动。
            # 静默吞掉会让用户「游标莫名归零」且无从排查，备份后至少能人工找回。
            try:
                bak = f"{self.path}.corrupt-{int(time.time())}"
                os.replace(self.path, bak)
                print(f"[0DAYE][通配符] 警告：状态文件损坏（{e}），已备份为 "
                      f"{os.path.basename(bak)} 并以空状态重建")
            except Exception as e2:
                print(f"[0DAYE][通配符] 警告：状态文件损坏（{e}），备份失败：{e2}")
            return
        if not isinstance(raw, dict):
            return
        with self._lock:
            for sect in ("seq", "lora_seq"):
                src = raw.get(sect)
                if isinstance(src, dict):
                    self.data[sect] = OrderedDict(
                        (str(k), int(v)) for k, v in src.items() if isinstance(v, (int, float)))
            for sect in ("last", "batch"):
                src = raw.get(sect)
                if isinstance(src, dict):
                    self.data[sect] = OrderedDict(src.items())

    def save(self, force=False):
        """整段（快照 + 写盘 + 替换）都在锁内，tmp 名再带线程号 —— 并发写不会写出混合内容。"""
        with self._lock:
            if not self._dirty and not force:
                return
            data = {
                "seq": dict(self.data["seq"]),
                "lora_seq": dict(self.data["lora_seq"]),
                "last": dict(self.data["last"]),
                "batch": dict(self.data["batch"]),
            }
            self._dirty = False
            tmp = f"{self.path}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                root = os.path.dirname(self.path) or "."
                os.makedirs(root, exist_ok=True)
                ok = False
                for attempt in range(2):   # Windows 上目标被读句柄占用时 replace 会失败，重试一次
                    try:
                        with open(tmp, "w", encoding="utf-8") as f:
                            json.dump(data, f, ensure_ascii=False)
                        os.replace(tmp, self.path)
                        ok = True
                        break
                    except OSError:
                        if attempt:
                            raise
                        time.sleep(0.02)
                if not ok:
                    raise OSError("state write failed")
            except Exception as e:  # 落盘失败不影响执行
                self._dirty = True
                print(f"[0DAYE][通配符] 警告：状态写盘失败：{e}")
            finally:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)   # 失败时不留半截 tmp
                except Exception:
                    pass

    # -- 游标
    def get_seq(self, key, kind="seq"):
        """读游标。命中即视为「用过」→ move_to_end 保护它不被淘汰；不置脏（不额外写盘）。"""
        with self._lock:
            d = self.data[kind]
            k = str(key)
            try:
                if k in d:
                    d.move_to_end(k)
                    return int(d[k])
                return 0
            except Exception:
                return 0

    def set_seq(self, key, value, kind="seq"):
        with self._lock:
            d = self.data[kind]
            k = str(key)
            d[k] = int(value)
            d.move_to_end(k)
            _trim_ordered(d, STATE_SEQ_CAP, k)
            self._dirty = True

    def bump_seq(self, key, delta, kind="seq"):
        self.set_seq(key, self.get_seq(key, kind) + int(delta), kind)

    def set_last(self, key, value):
        with self._lock:
            d = self.data["last"]
            k = str(key)
            d[k] = value
            d.move_to_end(k)
            _trim_ordered(d, STATE_LAST_CAP, k)
            self._dirty = True

    def set_batch(self, key, value):
        with self._lock:
            d = self.data["batch"]
            k = str(key)
            d[k] = value
            d.move_to_end(k)
            _trim_ordered(d, 32, k)
            self._dirty = True

    def reset(self, key=None, what="all"):
        with self._lock:
            if key is None:
                if what in ("all", "seq"):
                    self.data["seq"].clear()
                if what in ("all", "lora"):
                    self.data["lora_seq"].clear()
                if what in ("all", "last"):
                    self.data["last"].clear()
            else:
                prefix = str(key)
                for sect in ("seq", "lora_seq"):
                    if what in ("all", "seq" if sect == "seq" else "lora"):
                        for k in [k for k in self.data[sect] if k == prefix or k.startswith(prefix + ":")]:
                            self.data[sect].pop(k, None)
                if what in ("all", "last"):
                    for k in [k for k in self.data["last"] if k == prefix]:
                        self.data["last"].pop(k, None)
            self._dirty = True

    def snapshot(self, key=None):
        with self._lock:
            out = {"seq": {}, "lora_seq": {}, "last": {}}
            for sect in out:
                for k, v in self.data[sect].items():
                    if key is None or k == str(key) or k.startswith(str(key) + ":"):
                        out[sect][k] = v
            return out


def _trim_ordered(d, cap, newest_key=None):
    """真 LRU 裁剪：d 是 OrderedDict，头部=最久未使用、尾部=最近使用。

    读命中/写入都 move_to_end（见 StateStore），所以这里只需从头部淘汰；
    newest_key 再兜一层，保证本次刚写的键无论顺序如何都不会被删。
    """
    if len(d) <= cap:
        return
    for k in list(d.keys()):
        if len(d) <= cap:
            break
        if k != newest_key:
            d.pop(k, None)


_STORE = None
_STORE_LOCK = threading.RLock()


class _FrozenStore(object):
    """只读包装：派发模式下一批里每条任务都要算出完全相同的清单，
    因此期间禁止推进任何游标（否则第 2 条开始就整体错位）。"""

    __slots__ = ("base",)

    def __init__(self, base):
        self.base = base

    def get_seq(self, key, kind="seq"):
        return self.base.get_seq(key, kind)

    def set_seq(self, key, value, kind="seq"):
        pass

    def bump_seq(self, key, delta, kind="seq"):
        pass

    def set_last(self, key, value):
        pass

    def set_batch(self, key, value):
        pass

    def save(self, force=False):
        pass

    def reset(self, key=None, what="all"):
        pass

    def snapshot(self, key=None):
        return self.base.snapshot(key)


def get_store():
    global _STORE
    with _STORE_LOCK:
        if _STORE is None or _STORE.path != _STATE_FILE:
            _STORE = StateStore(_STATE_FILE)
        return _STORE


def reset_state(key=None, what="all"):
    st = get_store()
    st.reset(key, what)
    st.save()
    return True


def reset_state_checked(key=None, what="all", allow_all=False):
    """带护栏的重置：key 缺省/-1 视为「要清全部」，必须显式 allow_all 才放行。

    返回 {"ok": bool, "error": str, "scope": "all"|key}
    """
    k = key
    if isinstance(k, str):
        k = k.strip()
        try:
            k = int(k)
        except ValueError:
            k = k if k else None
    clear_all = k in (None, "", -1, "-1")
    if clear_all and not allow_all:
        return {"ok": False, "scope": "all",
                "error": "state_key=-1（清空全部节点游标）危险操作，需要显式 all=true 才执行"}
    try:
        if clear_all:
            reset_state(None, what)
            return {"ok": True, "scope": "all", "error": ""}
        reset_state(k, what)
        return {"ok": True, "scope": str(k), "error": ""}
    except Exception as e:
        return {"ok": False, "scope": str(k), "error": str(e)}


def last_text(state_key):
    """某节点最近一次执行的首条提示词（供保存节点回填元数据）。"""
    try:
        rec = get_store().data["last"].get(str(int(state_key)))
    except Exception:
        rec = None
    if isinstance(rec, dict):
        return str(rec.get("text") or "")
    return ""


def state_snapshot(key=None):
    return get_store().snapshot(key)


# ---------------------------------------------------------------- 队列工具

def _item_extra(item):
    try:
        if isinstance(item, (list, tuple)) and len(item) > 3:
            extra = item[3]
            if isinstance(extra, dict):
                return extra
    except Exception:
        pass
    return {}


def _batch_info(extra):
    info = (extra or {}).get("0daye_batch")
    return info if isinstance(info, dict) else {}


def iter_pending(prompt_queue):
    for item in list(getattr(prompt_queue, "queue", []) or []):
        yield item


def iter_running(prompt_queue):
    run = getattr(prompt_queue, "currently_running", None) or {}
    if isinstance(run, dict):
        for v in list(run.values()):
            yield v
    else:
        for v in list(run):
            yield v


def _delete_pending_item(prompt_queue, prompt_id):
    """按 prompt_id 删一个 pending 项，兼容各版本 delete_queue_item 的签名。

    ComfyUI 现在要求传「谓词函数」，旧版/分支里有传 id 或 (id, False) 的写法；
    依次尝试，任何一个成功即返回 True。
    """
    attempts = (
        (lambda a, pid=prompt_id: isinstance(a, (list, tuple)) and len(a) > 1 and a[1] == pid,),
        (prompt_id,),
        (prompt_id, False),
    )
    for args in attempts:
        try:
            prompt_queue.delete_queue_item(*args)
            return True
        except TypeError:
            continue
        except Exception:
            return False
    return False


def cancel_batch(prompt_queue, batch_id, action="remaining", node=None):
    """按 extra_data.0daye_batch.id 精确取消，绝不 wipe_queue。

    action: remaining=只删待执行项；current=只停当前；both=都做。
    返回 {"removed": n, "interrupted": bool}
    """
    removed, interrupted = 0, False
    if prompt_queue is None or not batch_id:
        return {"removed": 0, "interrupted": False}

    if action in ("remaining", "both"):
        for item in iter_pending(prompt_queue):
            info = _batch_info(_item_extra(item))
            if info.get("id") != batch_id:
                continue
            if node is not None and str(info.get("node")) != str(node):
                continue
            try:
                item_id = item[1]
            except Exception:
                continue
            if _delete_pending_item(prompt_queue, item_id):
                removed += 1

    if action in ("current", "both"):
        for item in iter_running(prompt_queue):
            info = _batch_info(_item_extra(item))
            if info.get("id") != batch_id:
                continue
            if node is not None and str(info.get("node")) != str(node):
                continue
            pid = item[1] if isinstance(item, (list, tuple)) and len(item) > 1 else None
            for fn_name, args in (("interrupt_if_running", (pid,)),
                                  ("interrupt_prompt", (pid,)),
                                  ("interrupt_if_running", ())):
                fn = getattr(prompt_queue, fn_name, None)
                if not callable(fn):
                    continue
                try:
                    fn(*args)
                    interrupted = True
                    break
                except TypeError:
                    continue
                except Exception:
                    break
            break

    return {"removed": removed, "interrupted": interrupted}


def list_same_node_pending(prompt_queue, node):
    """只读：pending 中同节点、但没有 0daye_batch 标记的历史排队项（交给用户手动删）。"""
    out = []
    for item in iter_pending(prompt_queue):
        extra = _item_extra(item)
        info = _batch_info(extra)
        if info.get("id"):
            continue
        try:
            prompt_obj = item[2]
        except Exception:
            prompt_obj = {}
        hit = False
        for _nid, nd in (prompt_obj or {}).items():
            if str(getattr(nd, "get", lambda *_: None)("class_type") or "") == "TextWildcardProcessor":
                hit = True
                break
        if not hit:
            continue
        if node not in (None, ""):
            if str(node) not in {str(k) for k in (prompt_obj or {})}:
                continue
        out.append({
            "id": item[1] if isinstance(item, (list, tuple)) and len(item) > 1 else "",
            "number": item[0] if isinstance(item, (list, tuple)) else 0,
            "prompt_id": item[1] if isinstance(item, (list, tuple)) and len(item) > 1 else "",
        })
    return out


def delete_queue_items(prompt_queue, item_ids):
    """显式 id 删除（前端二次确认后调用）；item_ids 是 prompt_id。"""
    removed = 0
    for iid in item_ids or []:
        if iid and _delete_pending_item(prompt_queue, iid):
            removed += 1
    return removed


def delete_queue_items_checked(prompt_queue, node, item_ids):
    """带白名单的删除：只允许删「同节点且无批次标记」的排队项，其余忽略。

    返回 {"removed": n, "ignored": m}；ignored = 请求里被拒绝的 id 数。
    """
    ids = [i for i in (item_ids or [])]
    if not ids:
        return {"removed": 0, "ignored": 0}
    allowed = {it["id"] for it in list_same_node_pending(prompt_queue, node)}
    keep = [i for i in ids if i in allowed]
    ignored = len(ids) - len(keep)
    removed = delete_queue_items(prompt_queue, keep)
    return {"removed": removed, "ignored": ignored + (len(keep) - removed)}


# ---------------------------------------------------------------- 批次暂停 / 继续（快照）
# ComfyUI 内核没有「暂停队列」：中断当前后 pending 会立刻接着跑。所以只能
# 「把本批剩余项撤出队列 → 存快照 → 之后原样放回」。快照保留原始 6 元组
# (number, prompt_id, prompt, extra_data, outputs_to_execute, sensitive)，
# 放回时 prompt_id / dispatch_index / dispatch_cursor / 每条 seed 全部不变，
# 批内顺序不错位，已完成项也不会重跑。
_BATCH_SNAP_FILE = os.path.join(USER_DATA_DIR, "wildcard_batches.json")
BATCH_SNAP_MAX = 2              # 最多保留几批暂停快照（LRU）
BATCH_SNAP_TTL = 7 * 24 * 3600  # 快照保留 7 天


def _load_batch_snaps():
    """读快照；文件坏了就备份成 .corrupt-<时间戳> 后重建，不让它阻塞使用。"""
    try:
        with open(_BATCH_SNAP_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        try:
            ts = time.strftime("%Y%m%d-%H%M%S")
            os.replace(_BATCH_SNAP_FILE, _BATCH_SNAP_FILE + ".corrupt-" + ts)
        except Exception:
            pass
        return {}


def _save_batch_snaps(data):
    """原子写 + LRU 保留 BATCH_SNAP_MAX 批 + 过期清理。"""
    os.makedirs(os.path.dirname(_BATCH_SNAP_FILE) or ".", exist_ok=True)
    now = time.time()
    rows = sorted(((data or {}).items()),
                  key=lambda kv: float((kv[1] or {}).get("pausedAt") or 0), reverse=True)
    keep = {}
    for k, v in rows:
        if not isinstance(v, dict):
            continue
        if now - float(v.get("pausedAt") or 0) > BATCH_SNAP_TTL:
            continue
        if len(keep) >= BATCH_SNAP_MAX:
            break
        keep[k] = v
    tmp = _BATCH_SNAP_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False)
    os.replace(tmp, _BATCH_SNAP_FILE)
    return keep


def _item_payload(item):
    """队列元组 → 可 JSON 化的快照项（保留 sensitive，放回时原样使用）。"""
    def _jsonable(v, dflt):
        try:
            json.dumps(v)
            return v
        except Exception:
            return dflt

    def _at(i, dflt):
        try:
            return item[i]
        except Exception:
            return dflt

    return {
        "number": float(_at(0, 0) or 0),
        "prompt_id": _at(1, ""),
        "prompt": _jsonable(_at(2, {}), {}),
        "extra_data": _jsonable(_at(3, {}), {}),
        "outputs_to_execute": list(_at(4, []) or []),
        "sensitive": _jsonable(_at(5, {}), {}),
    }


def collect_batch_items(prompt_queue, batch_id, node=None, include_running=False):
    """只按 extra_data.0daye_batch.id（可选再加 node）精确匹配本批的 pending / running。"""
    out = {"pending": [], "running": [], "pending_ids": [], "running_ids": []}
    if prompt_queue is None or not batch_id:
        return out

    def _match(it):
        info = _batch_info(_item_extra(it))
        if info.get("id") != batch_id:
            return False
        if node is not None and str(node) != "" and str(info.get("node")) != str(node):
            return False
        return True

    for it in iter_pending(prompt_queue):
        if _match(it):
            out["pending"].append(it)
            try:
                out["pending_ids"].append(it[1])
            except Exception:
                pass
    if include_running:
        for it in iter_running(prompt_queue):
            if _match(it):
                out["running"].append(it)
                try:
                    out["running_ids"].append(it[1])
                except Exception:
                    pass
    else:
        for it in iter_running(prompt_queue):
            if _match(it):
                try:
                    out["running_ids"].append(it[1])
                except Exception:
                    pass
    return out


def pause_batch(prompt_queue, batch_id, node=None, done=None, fingerprint="", total=None,
                start_cursor=None, include_running=False):
    """暂停本批：撤出 pending（可选连正在跑的那条一起撤）并存快照。绝不 wipe_queue。

    返回 {"paused": n, "deleted": n, "running": [id...], "done": [...], "ok": bool}
    """
    res = {"ok": True, "paused": 0, "deleted": 0, "running": [], "done": list(done or [])}
    if prompt_queue is None or not batch_id:
        return {"ok": False, "error": "缺少 batch_id 或队列不可用", "paused": 0,
                "deleted": 0, "running": [], "done": list(done or [])}
    got = collect_batch_items(prompt_queue, batch_id, node, include_running)
    res["running"] = list(got["running_ids"])
    items = list(got["pending"])
    if include_running:
        items += list(got["running"])
    payloads = [_item_payload(it) for it in items]
    snaps = _load_batch_snaps()
    prev = snaps.get(batch_id) or {}
    # 合并上一次快照里还没跑完的项（重复暂停 / “立即暂停”只多抓到 running 时都要保留）
    by_id = {}
    for it in list(prev.get("items") or []):
        pid = (it or {}).get("prompt_id")
        if pid:
            by_id[pid] = it
    for it in payloads:
        pid = (it or {}).get("prompt_id")
        if pid:
            by_id[pid] = it
    payloads = list(by_id.values())
    done_all = list(dict.fromkeys(list(prev.get("done") or []) + list(res["done"])))
    res["done"] = done_all
    snaps[batch_id] = {
        "batchId": batch_id,
        "node": node,
        "total": int(total or prev.get("total") or 0),
        "startCursor": start_cursor if start_cursor is not None else prev.get("startCursor"),
        "createdAt": prev.get("createdAt") or time.time(),
        "pausedAt": time.time(),
        "done": done_all,
        "fingerprint": fingerprint or prev.get("fingerprint") or "",
        "items": payloads,
    }
    _save_batch_snaps(snaps)   # 先落盘再删队列：宁可重复也不要丢
    for it in got["pending"]:
        pid = it[1] if isinstance(it, (list, tuple)) and len(it) > 1 else None
        if pid and _delete_pending_item(prompt_queue, pid):
            res["deleted"] += 1
    if include_running:
        for it in got["running"]:
            pid = it[1] if isinstance(it, (list, tuple)) and len(it) > 1 else None
            for fn_name, args in (("interrupt_if_running", (pid,)),
                                  ("interrupt_prompt", (pid,)),):
                fn = getattr(prompt_queue, fn_name, None)
                if callable(fn):
                    try:
                        fn(*args)
                        break
                    except TypeError:
                        continue
                    except Exception:
                        break
    res["paused"] = len(payloads)
    return res


def _next_queue_number(prompt_queue):
    """排到当前队列末尾用的起始 number（批内 +i，保证相对顺序不变）。"""
    mx = 0.0
    for it in list(iter_pending(prompt_queue)) + list(iter_running(prompt_queue)):
        try:
            mx = max(mx, float(it[0]))
        except Exception:
            continue
    return mx + 1


def resume_batch(prompt_queue, batch_id, node=None):
    """继续本批：把快照里的原始项原样放回队列（prompt_id / 序号 / 种子都不变）。

    幂等：已经在队列里的 prompt_id 会跳过，不会重复注入。
    """
    snaps = _load_batch_snaps()
    rec = snaps.get(batch_id)
    if not rec:
        return {"ok": False, "error": "没有找到该批次的暂停快照（可能已被放弃或过期）"}
    if prompt_queue is None:
        return {"ok": False, "error": "队列不可用"}
    have = set()
    for it in iter_pending(prompt_queue):
        try:
            have.add(it[1])
        except Exception:
            pass
    for it in iter_running(prompt_queue):
        try:
            have.add(it[1])
        except Exception:
            pass
    base = _next_queue_number(prompt_queue)
    resumed, skipped = 0, 0
    for i, item in enumerate(rec.get("items") or []):
        pid = (item or {}).get("prompt_id")
        if not pid:
            continue
        if pid in have:
            skipped += 1
            continue
        payload = (
            base + i,
            pid,
            item.get("prompt") or {},
            item.get("extra_data") or {},
            list(item.get("outputs_to_execute") or []),
            item.get("sensitive") or {},
        )
        try:
            prompt_queue.put(payload)
        except Exception as e:
            rec["resumedAt"] = time.time()
            snaps[batch_id] = rec
            _save_batch_snaps(snaps)
            return {"ok": False, "error": f"放回队列失败：{e}", "resumed": resumed, "skipped": skipped}
        have.add(pid)
        resumed += 1
    rec["resumedAt"] = time.time()
    rec["items"] = []          # 已放回，快照只留进度账，避免重复继续
    snaps[batch_id] = rec
    _save_batch_snaps(snaps)
    return {"ok": True, "resumed": resumed, "skipped": skipped,
            "total": int(rec.get("total") or 0), "done": list(rec.get("done") or [])}


def abandon_batch(batch_id):
    """放弃本批：删掉暂停快照（已完成的不受影响）。"""
    snaps = _load_batch_snaps()
    had = snaps.pop(batch_id, None)
    if had is not None or snaps:
        _save_batch_snaps(snaps)
    return {"ok": True, "removed": 1 if had is not None else 0}


def batch_progress(prompt_queue, batch_id, sent=None, node=None):
    """进度账：done = 快照里记的 done ∪ 当前 history 里出现过的本批 id。

    ComfyUI 的 history 只在内存里，重启后为空 —— 所以 done 必须同时抄进快照。
    """
    rec = _load_batch_snaps().get(batch_id) or {}
    sent_ids = [str(x) for x in (sent or []) if x]
    if not sent_ids:
        sent_ids = [str((x or {}).get("prompt_id")) for x in (rec.get("items") or [])
                    if (x or {}).get("prompt_id")]
    hist = {}
    if prompt_queue is not None:
        hist = getattr(prompt_queue, "history", None) or {}
    done_set = set(rec.get("done") or [])
    for pid in sent_ids:
        if pid in hist:
            done_set.add(pid)
    got = collect_batch_items(prompt_queue, batch_id, node, True)
    pending_ids = list(got.get("pending_ids") or [])
    running_ids = list(got.get("running_ids") or [])
    snap_items = list(rec.get("items") or [])
    return {
        "ok": True,
        "batch_id": batch_id,
        "total": int(rec.get("total") or len(sent_ids) or 0),
        "done": sorted(done_set),
        "doneCount": len(done_set),
        # 待跑 = 队列里还在的 + 快照里暂停保存的
        "pendingCount": len(pending_ids) + len(snap_items),
        "pending": pending_ids,
        "running": running_ids,
        "runningCount": len(running_ids),
        "paused": bool(snap_items),
        "pausedAt": float(rec.get("pausedAt") or 0),
        "fingerprint": rec.get("fingerprint") or "",
    }


# ---------------------------------------------------------------- 节点主流程

_MODE_MAP = {
    "随机": "random",
    "顺序": "seq",
    "固定": "fixed",
    "全部(批量)": "all",
    # 旧版本的「逐行推进」与「顺序」行为完全等价，该选项已合并进「顺序」；
    # 保留别名只为「老工作流 / 直接调 API 送旧值」仍按顺序推进（行为不变）。
    "逐行推进": "seq",
}


def _template_bucket(template):
    return "tpl:" + hashlib.sha256((template or "").encode("utf-8")).hexdigest()[:8]


def _file_entries_for(dir_key, file_sel):
    """按 wildcard_dir + wildcard_file 取基准词库行（批量按行的数据源）。"""
    if not dir_key:
        return []
    if not file_sel or file_sel == WHOLE_DIR:
        return dir_entries(dir_key)
    rel_sel = file_sel.replace("\\", "/").strip("/")
    files = dir_files(dir_key)
    legacy = False
    if not files:                                  # 老 Impact 键定位不到目录 → 按文件名回退
        legacy, _rel = _impact_key(dir_key)
        if legacy:
            files = _impact_files(rel_sel)
    out = []
    for f in files:
        rel = f["rel"] if legacy else _rel_in_dir(f, dir_key)
        if rel == rel_sel or os.path.splitext(rel)[0] == os.path.splitext(rel_sel)[0]:
            for w, t in read_entries(f["abs"]):
                out.append((f"{f['root']}/{f['rel']}", w, t))
    return out


def _decode_stats(dir_key, tokens, base_entries):
    """统计有多少词库不是 UTF-8 解码（GBK/latin-1），供面板提示「可能乱码」。"""
    paths = set()
    for f in (dir_files(dir_key) if dir_key else []):
        paths.add(f["abs"])
    for tok in tokens:
        if tok[0] == "ref":
            for f in _match_files(tok[1]):
                paths.add(f["abs"])
    hints = decode_hints(paths)
    out = {"gbk": 0, "latin1": 0, "names": []}
    for p, enc in hints.items():
        if enc in ("gbk", "gb18030", "gb2312"):
            out["gbk"] += 1
        elif enc == "latin-1":
            out["latin1"] += 1
        else:
            continue
        out["names"].append(os.path.basename(p))
    out["names"] = sorted(out["names"])[:3]
    return out


def plan_size(template, pick_mode="随机", batch_source="按行", max_tasks=100,
              wildcard_dir="", wildcard_file=WHOLE_DIR):
    """本次执行会产出多少条（与 run_node 的计划一致，供前端批量排队）。"""
    tokens = effective_tokens(template, wildcard_dir, wildcard_file)
    if pick_mode != "全部(批量)":
        return 1
    max_tasks = max(1, min(1000, int(max_tasks or 100)))
    if batch_source == "按组合":
        return max(1, min(plan_product(collect_point_cards(tokens)), max_tasks))
    _point, ref_lines = first_ref_point(tokens)
    if ref_lines:
        return max(1, min(ref_lines, max_tasks))
    return 1


def preview_counts(template, wildcard_dir="", wildcard_file="", max_depth=64,
                   pick_mode="随机", batch_source="按行", max_tasks=100, state_key=0):
    """统计接口：组合数 / 行数 / 本批条数 / 当前游标（前端状态行 + 排队时固化游标）。"""
    tokens = effective_tokens(template, wildcard_dir, wildcard_file)
    ctx = _CountCtx(max_depth=max(1, int(max_depth or 64)))
    combo = count_tokens(tokens, ctx)
    base = _file_entries_for(wildcard_dir, wildcard_file)
    cards = collect_point_cards(tokens)
    try:
        skey = int(state_key if state_key is not None else 0)
    except (TypeError, ValueError):
        skey = 0
    if skey < 0:
        skey = 0
    ref_key = _first_ref_key(tokens)
    cursor = get_store().get_seq(f"{skey}:wc:{_norm_query(ref_key)}") if ref_key else 0
    _point, ref_lines = first_ref_point(tokens)
    return {
        "combo": combo,
        "combo_text": format_count(combo),
        "lines": len(base),
        # 模板里第一个 __引用__（空模板的隐式引用 @sel: 不算）：面板据此显示「引用：__x__」
        # 和该引用的行数（词库目录已隐藏，行数要跟着模板引用走才有意义）
        "ref_key": "" if ref_key.startswith(_VIRTUAL_REF_PREFIX) else ref_key,
        "ref_lines": ref_lines,
        "enumeration": plan_product(cards),
        "points": len(cards),
        "batch": plan_size(template, pick_mode, batch_source, max_tasks,
                           wildcard_dir, wildcard_file),
        "unknown": bool(ctx.unknown),
        "dirs": len(list_dirs()),
        "files": len(build_index()["files"]),
        "decode": _decode_stats(wildcard_dir, tokens, base),
        "cursor": cursor,
        # 老工作流里选了 Impact/… 时的兼容提示（不再读第三方插件目录）
        "notice": impact_notice(wildcard_dir, wildcard_file),
    }


def run_node(template="", wildcard_dir="", wildcard_file=WHOLE_DIR,
             pick_mode="随机", seed=0, max_tasks=100, batch_source="按行",
             line_index=1, state_key=-1, max_depth=64, sequence_scope="仅词库行",
             lora_mode="不使用", lora_count=1, lora_count_mode="固定",
             lora_count_min=1, lora_count_max=1, lora_dir="", lora_name="",
             lora_custom="",
             lora_weight_mode="固定", lora_weight=1.0, lora_weight_min=0.6,
             lora_weight_max=1.0, lora_weights="", lora_weight_jitter=0.0,
             lora_trigger_switch=True, lora_trigger_layout="整段一行", lora_trigger_sep=", ",
             lora_clip_weight=-1.0, trigger_text=None,
             lora_seed_offset=0, dispatch_index=-1, dispatch_mode=False,
             dispatch_cursor=-1, dry_run=False):
    """一次执行的全部计算（节点层只负责传参 + 组装输出）。

    dry_run=True：预览用，只读游标、不推进、不落盘（顺序也只算不写）。
    """
    template = template or ""
    state_key = int(state_key if state_key is not None else -1)
    if state_key < 0:
        state_key = 0   # 前端正常会写入节点 id；直调兜底 0
    max_depth = max(1, int(max_depth or 64))
    max_tasks = max(1, min(1000, int(max_tasks or 100)))
    line_index = max(1, int(line_index or 1))

    store = get_store()
    # 派发模式：整批由前端逐条送出，每条都重算同一份清单 → 期间冻结游标；
    # dry_run（预览）同理只读不写。
    eff_store = _FrozenStore(store) if (dispatch_mode or dry_run) else store
    mode = _MODE_MAP.get(pick_mode, "random")
    scope_all = (sequence_scope == "整句模板")

    tokens = effective_tokens(template, wildcard_dir, wildcard_file)
    ctx_count = _CountCtx(max_depth=max_depth)
    combo = count_tokens(tokens, ctx_count)

    base_entries = _file_entries_for(wildcard_dir, wildcard_file)
    ref_point, ref_lines = first_ref_point(tokens)
    line_total = ref_lines or len(base_entries)
    ref_key = _first_ref_key(tokens)
    ref_seq_key = f"{state_key}:wc:{_norm_query(ref_key)}" if ref_key else ""

    # ---- 任务计划：每条任务 = 一份结构点覆盖表
    tasks_overrides = [{}]
    plan_note = ""
    start = 0   # 按行批次的起始游标（派发推进时要用，先初始化避免未定义）
    if mode == "all":
        if batch_source == "按组合":
            cards = collect_point_cards(tokens)
            total = plan_product(cards)
            n = max(1, min(total, max_tasks))
            tasks_overrides = [dict(zip(range(len(cards)), digits_for(i, cards)))
                               for i in range(n)]
            plan_note = f"按组合 {n}/{total if total < MAX_COUNT else '≥%d' % MAX_COUNT}"
            if total > max_tasks:
                plan_note += f"（已按最大任务数 {max_tasks} 截断）"
        else:
            if ref_point is not None and ref_lines > 0:
                n = max(1, min(ref_lines, max_tasks))
                # 从当前游标处开始逐行取，跑完再把游标推进 N；
                # 派发模式优先用前端固化的起始游标（批次内其它执行推进游标也不会错位）。
                # 注意 0 是合法固化值（新节点最常见），不能用 `or -1` 判空（会把 0 当未设置）
                start = eff_store.get_seq(ref_seq_key) if ref_seq_key else 0
                if dispatch_mode and dispatch_cursor is not None and int(dispatch_cursor) >= 0:
                    start = int(dispatch_cursor)
                tasks_overrides = [{ref_point: (start + i) % ref_lines} for i in range(n)]
                plan_note = f"按行 {n}/{ref_lines}（起 {start % ref_lines + 1}）"
                if ref_lines > max_tasks:
                    plan_note += f"（已按最大任务数 {max_tasks} 截断）"
            else:
                plan_note = "按行：模板里没有词库引用，只输出 1 条"

    tpl_bucket = _template_bucket(template)
    texts, picked_all, missing_all, empty_all, truncated = [], [], set(), set(), False
    for task_i, ov in enumerate(tasks_overrides):
        ctx = Ctx(mode=mode,
                  seed=seed, store=eff_store, state_key=state_key,
                  scope_all=scope_all, line_index=line_index,
                  max_depth=max_depth, overrides=ov,
                  task_index=task_i, tpl_bucket=tpl_bucket)
        # 用 tokens（而非模板字符串）展开：模板留空时 tokens 里是隐式词库引用
        txt = expand_tokens(tokens, ctx, 0, 0)
        texts.append(txt)
        picked_all.append(ctx.picked)
        missing_all |= ctx.missing
        empty_all |= ctx.empty
        truncated = truncated or ctx.truncated or ctx.depth_exceeded

    # 全部(批量)：整批跑完把主词库游标推进 N，避免下一轮还从同一行开始
    if mode == "all" and ref_seq_key and not dispatch_mode:
        eff_store.bump_seq(ref_seq_key, len(texts))

    # ---- 派发模式：只输出指定序号的这一条（在报告组装前完成，游标行才能反映推进后的值）
    batch_n = len(texts)
    dispatch_bits = []
    if dispatch_mode and texts:
        sel = int(dispatch_index if dispatch_index is not None else -1)
        # 越界（排队期间改小了最大任务数等）时夹到有效范围并说明，避免静默输出第 1 条
        if sel >= len(texts):
            dispatch_bits.append(f"派发序号 {sel} 越界（本批 {len(texts)} 条），已改用最后一条")
            sel = len(texts) - 1
        if sel < 0:
            sel = 0
        texts = [texts[sel]]
        picked_all = [picked_all[sel]]
        dispatch_bits.append(f"派发 #{sel + 1}")
        # 每条派发任务完成后把主词库游标推进到「固化起点 + 本条序号 + 1」（只前进不后退）：
        # 停止/暂停/放弃时游标天然停在最后完成的那条，下次排队从断点继续；
        # 两批交叠或旧批恢复重放也不会把游标卷回去。按组合枚举不走游标，不推进。
        if (not dry_run and mode == "all" and batch_source != "按组合"
                and ref_seq_key and ref_lines > 0):
            target = start + sel + 1
            if target > store.get_seq(ref_seq_key):
                store.set_seq(ref_seq_key, target)

    # 顺序：游标在展开时已逐条推进，落盘后重启可续
    report_bits = []
    cursor_info = f"游标 {store.get_seq(ref_seq_key)}" if ref_seq_key else ""
    report_bits.append(f"模式 {pick_mode}")
    if line_total:
        report_bits.append(f"行数 {line_total}")
    report_bits.append(f"结构组合数 {format_count(combo)}（未去重）")
    if plan_note:
        report_bits.append(plan_note)
    report_bits.append(f"本批 {batch_n}")
    if cursor_info:
        report_bits.append(cursor_info)
    if missing_all:
        report_bits.append("缺词库 " + "、".join(sorted(missing_all)[:3]))
    if empty_all:
        report_bits.append("词库无有效行（空文件或全是注释） " + "、".join(sorted(empty_all)[:3]))
    _impact_note = impact_notice(wildcard_dir, wildcard_file)
    if _impact_note:
        report_bits.append(_impact_note)
    dec = _decode_stats(wildcard_dir, tokens, base_entries)
    if dec["gbk"] or dec["latin1"]:
        fname = "、".join(dec["names"][:2])
        report_bits.append(f"{dec['gbk'] + dec['latin1']} 个词库按 GBK/latin-1 解码（{fname}），如显示乱码请另存为 UTF-8")
    if truncated:
        report_bits.append("存在循环/超深引用，已按原文保留")
    if ctx_count.unknown:
        report_bits.append("组合数含循环引用，无法精确统计")
    report_bits.extend(dispatch_bits)

    # ---- LoRA（逐条独立重抽；标签之间单个空格，最终统一收到提示词末尾）
    lora_plans = []
    lora_tag_lists = []
    for i in range(len(texts)):
        picks = plan_lora(lora_mode, lora_dir, lora_name, lora_count, lora_count_mode,
                          lora_count_min, lora_count_max, lora_weight_mode,
                          lora_weight, lora_weight_min, lora_weight_max, lora_weights,
                          lora_weight_jitter, seed, state_key, i, lora_seed_offset, eff_store,
                          custom_text=lora_custom)
        lora_plans.append(picks)
        # 标签名用解析后的真实条目（大小写/省略扩展名都对齐到清单里的写法），只写文件名
        lora_tag_lists.append(
            [t for t in (lora_tag(resolve_lora_name(nm), w, lora_clip_weight)
                         for nm, w in picks) if t])
    lora_syntax_list = [" ".join(tags) for tags in lora_tag_lists]

    # 自定义列表的说明：空列表退化为不挂；清单里没有的名字不静默挂载，写进报告
    if lora_mode == "自定义列表":
        _custom_items = _parse_custom_loras(lora_custom)
        if not _custom_items:
            report_bits.append("自定义 LoRA 列表为空，本条不挂 LoRA")
        else:
            report_bits.append(f"自定义 LoRA {len(_custom_items)} 项")
            _unk = custom_lora_unknown(_custom_items)
            if _unk:
                report_bits.append("自定义列表里未在 LoRA 清单 " + "、".join(_unk[:3]))

    # ---- 触发词拼接：sidecar（按 LoRA 顺序）> 动态端口，去重保序，统一拼在段首
    port_words = [t.strip() for t in re.split(r"[,，\n]+", (trigger_text or "")) if t.strip()]
    trig_enabled = bool(lora_trigger_switch)
    trig_notes = set()
    final_texts = []
    for i, txt in enumerate(texts):
        # 每个 LoRA 一组触发词（动态端口词单独一组）：「每 LoRA 一行」按组换行，
        # 组内仍用分隔符连接；跨组全局去重保序（先出现的 LoRA 优先保留重复词）
        groups = []
        if trig_enabled:
            for nm, _w in lora_plans[i]:
                got = lora_trigger_words(nm)
                if got.get("note"):
                    trig_notes.add(str(got["note"]))
                g = []
                for w in got["words"]:
                    g.extend(t.strip() for t in re.split(r"[,，\n]+", w) if t.strip())
                if g:
                    groups.append(g)
        if port_words:
            groups.append(list(port_words))
        seen, uniq, uniq_groups = set(), [], []
        for g in groups:
            ug = []
            for w in g:
                if w and w not in seen:
                    seen.add(w)
                    uniq.append(w)
                    ug.append(w)
            if ug:
                uniq_groups.append(ug)
        # 触发词固定拼在段首（不再提供段首/段尾开关）
        body = txt
        if uniq:
            if lora_trigger_layout == "每 LoRA 一行":
                trig_str = "\n".join(lora_trigger_sep.join(g) for g in uniq_groups)
                body = _seam_join(trig_str, body, "\n")
            else:
                trig_str = lora_trigger_sep.join(uniq)
                body = _seam_join(trig_str, body, lora_trigger_sep)
        # 标签一律集中在提示词末尾（正文里已经写好的 <lora:…> 也一并摘出来收到末尾），
        # 标签之间、标签与正文之间都只留一个空格，避免出现双空格
        body, inline_tags = split_lora_tags(body)
        if inline_tags:
            # 摘掉标签的位置可能留下双空格/行首空白，收一下（没摘标签就不动正文）
            body = collapse_spaces(body).strip()
        tags, seen_tag = [], set()
        for t in lora_tag_lists[i] + inline_tags:
            k = lora_tag_name(t)
            if k in seen_tag:
                continue
            seen_tag.add(k)
            tags.append(t)
        final_texts.append(_seam_join(body, " ".join(tags), " ") if tags else body)

    # sidecar 读不到的说明（坏 JSON / 没有触发词字段）进报告，不静默
    for _note in sorted(trig_notes)[:3]:
        report_bits.append("触发词 " + _note)

    # ---- picked / report
    picked_str = []
    for picks in picked_all:
        if not picks:
            picked_str.append("")
            continue
        vals = []
        for label, txt in picks[:6]:
            vals.append(txt)
        picked_str.append(" | ".join(_truncate(v, 40) for v in vals))

    report = " ｜ ".join(report_bits)

    st_last = {
        "mode": pick_mode,
        "batch": len(final_texts),
        "report": report,
        "text": final_texts[0] if final_texts else "",
        "picked": picked_str[0] if picked_str else "",
        "lora": lora_syntax_list[0] if lora_syntax_list else "",
    }
    # dry_run（面板输出预览）绝不写 last / 落盘：last 是「保存图像元数据」的兜底来源，
    # 预览文本不含 LoRA 标签/触发词，写进去会污染元数据；预览也不该造成磁盘写入。
    if not dry_run:
        store.set_last(str(state_key), st_last)
        store.save()

    return {
        "text": final_texts[0] if final_texts else "",
        "text_list": final_texts,
        "picked": picked_str[0] if picked_str else "",
        "picked_list": picked_str,
        "lora_list": lora_syntax_list,
        "lora_syntax": lora_syntax_list[0] if lora_syntax_list else "",
        "report": report,
        "count": combo,
        "line_total": line_total,
        "cursor": store.get_seq(ref_seq_key) if ref_seq_key else 0,
        "mode": pick_mode,
    }


def _first_ref_key(tokens):
    for tok in tokens:
        if tok[0] == "ref":
            return tok[1]
    return ""


def fingerprint(**kw):
    """指纹：顺序（含旧版已合并的「逐行推进」）/全部(批量) 与 LoRA 轮转随游标变化；其余随模板与词库文件变化。"""
    pick_mode = kw.get("pick_mode", "随机")
    if pick_mode == "逐行推进":
        pick_mode = "顺序"   # 旧选项已合并：按「顺序」算指纹，老工作流指纹不会因改名而变
    state_key = int(kw.get("state_key", -1) or -1)
    if state_key < 0:
        state_key = 0
    tpl = kw.get("template") or ""
    dir_key = kw.get("wildcard_dir") or ""
    file_sel = kw.get("wildcard_file") or WHOLE_DIR

    paths = []
    try:
        for f in (dir_files(dir_key) if dir_key else []):
            paths.append(f["abs"])
        for tok in parse_template(tpl):
            if tok[0] == "ref":
                for f in _match_files(tok[1]):
                    paths.append(f["abs"])
    except Exception:
        pass

    store = get_store()
    seq_part = ""
    if pick_mode in ("顺序", "全部(批量)"):
        seq_part = json.dumps(store.snapshot(state_key).get("seq", {}), sort_keys=True)
    if kw.get("lora_mode") == "目录轮转":
        seq_part += json.dumps(store.snapshot(state_key).get("lora_seq", {}), sort_keys=True)

    raw = "|".join([
        tpl, dir_key, file_sel, pick_mode, str(kw.get("seed", 0)),
        str(kw.get("max_tasks", 100)), str(kw.get("batch_source", "按行")),
        str(kw.get("line_index", 1)), str(kw.get("max_depth", 64)),
        str(kw.get("sequence_scope", "仅词库行")), str(kw.get("lora_mode", "")),
        str(kw.get("lora_dir", "")), str(kw.get("lora_name", "")),
        str(kw.get("lora_custom", "")),
        str(kw.get("lora_count", 1)), str(kw.get("lora_weight", 1.0)),
        # 影响输出的 LoRA/派发参数必须全部入指纹：漏一个，改它就会被执行缓存
        # 判成「没变化」而复用旧结果（曾漏权重范围/触发词开关等 12 项）
        str(kw.get("lora_count_mode", "固定")), str(kw.get("lora_count_min", 1)),
        str(kw.get("lora_count_max", 1)),
        str(kw.get("lora_weight_mode", "固定")), str(kw.get("lora_weight_min", 0.6)),
        str(kw.get("lora_weight_max", 1.0)), str(kw.get("lora_weights", "")),
        str(kw.get("lora_weight_jitter", 0.0)), str(kw.get("lora_clip_weight", -1.0)),
        str(kw.get("lora_trigger_switch", True)),
        str(kw.get("lora_trigger_layout", "整段一行")),
        str(kw.get("lora_trigger_sep", ", ")), str(kw.get("lora_seed_offset", 0)),
        str(kw.get("dispatch_mode", False)), str(kw.get("dispatch_cursor", -1)),
        str(kw.get("trigger_text") or ""),
        str(kw.get("dispatch_index", -1)), seq_part, file_fingerprint(paths),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
