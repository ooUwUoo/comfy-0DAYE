# -*- coding: utf-8 -*-
"""
文本缓存 / 上游 / 历史（带历史回溯）节点 —— comfy_0DAYE  v3

用途：
  接住上游 LLM（提示词优化/翻译等）输出的文本，解决「跑一次得到好结果后，
  不想每次跑图都重新调 LLM」的问题。

三种模式（mode）：
  - 自动（默认）：自动判定，按优先级
      ① override_text 非空 → 输出它并记入历史（手动粘贴/回填写入后运行 = 自动固定）
      ② 上游 text 非空     → 直通并记入历史（默认直通显示）
      ③ 否则（上游被静音/未接）→ 输出历史[history_index]（自动固定上一轮）
  - 上游：无条件输出上游 text（非空时记入历史）
  - 历史：无条件输出历史[history_index]（上一轮结果复用，即原「固定」）

（v3 已移除「手动」模式：自动① 在 override_text 非空时行为与之相同，
    唯一差异（override 为空时手动输出空串而非回退）无实际用途。）

text 为纯连线输入端口（force_input：绿色圆点、无文本框，optional → 位于其它控件下方），
接上游直通；手动输入/覆盖请用 override_text 文本框：「回填」按钮写入它并切
mode=自动，清空它即可恢复直通（面板标题栏「清空下框」按钮一键清空）。

触发词前缀（v4 新增，三种模式外层统一生效，输出恒为「前缀 + 主体」，前缀固定段首）：
  - prefix：多行文本框（框前小圆点可拖线转端口），手动触发词，逗号/换行分隔，可随时增删改，随工作流保存；
    冻结 override_text 后仍可独立改前缀，下次出图即生效、不破坏冻结。
  - trigger_text：optional + forceInput 纯端口，接 LoraManager 等加载器的 trigger_words 输出，
    随 LoRA 开关动态变化（仅 active 的 LoRA 贡献词）；未接/静音收 None 兜底空。
  - 手动框词在前、动态端口词在后，保序去重，空项自动跳过（兼容 LoraManager 的 ",, " 分隔）。
  - 历史里记的是拼接后的完整文本；回填的全文若已带当前前缀则不重复拼接。

历史：
  - 按 history_key 分抽屉隔离。key = -1 表示「自动」：前端会在节点创建时把当前
    节点实例编号写入该 widget，使每个节点实例各自独立一份历史；填入具体数字则
    手动分组，相同数字共享同一份历史（API/CLI 直调未经过前端时 -1 兜底归 0 号）。
  - 每抽屉条数由节点参数 history_max 决定（默认 100，可调 1–1000，步长 1；超限按先进先出
    丢最旧的）；「本次实际用过的文本」一律置顶（`_promote`）：回放旧条目（自动③索引>0 /
    显式历史模式 / 回填后运行）会移到 0 号位，整抽屉去重、总数不增，因此不会产生重复条目；
    只有全新文本才新增（`_record`）。
  - 自动③ 给旧条目拼上新前缀时记 wb=[裸主体, 拼好文本]，下次换前缀先还原裸主体，避免叠前缀。
  - 持久化到 ComfyUI/user/0DAYE/text_cache_history/<history_key>.json：每个抽屉一个文件，
    记录变更只重写变动的那一个桶（短时间去抖合并写，节点执行结束时强制落盘）；重启自动恢复。
    旧版单文件 text_cache_history.json 在启动时自动拆分迁移，迁移后原名改名为
    text_cache_history.json.migrated 保留（不静默删除用户数据）。
    面板标题栏「清空历史」按钮经 API 路由清当前节点抽屉（内存+磁盘同步）。
  - 面板每行的「加入」按钮把该条文本追加到节点参数 append_txt_path 指定的 txt（一行一条、
    追加不覆盖、按行去重）；该写入同样走 HTTP 路由（execute 是类方法，拿不到当前节点面板状态）。
"""

import atexit
import json
import os
import re
import threading
import time

import folder_paths
from comfy_api.latest import io

# 每抽屉条数上限：节点参数 history_max 可调（默认 100、下限 1、上限 1000、步长 1），
# 超限按先进先出丢最旧的。MAX_HISTORY_MAX 同时是启动加载的硬顶兜底
# （history_max 存在工作流 widget 里，加载期拿不到节点参数值）。
DEFAULT_HISTORY_MAX = 100
MAX_HISTORY_MAX = 1000

# 写盘去抖：连续多次记录合并成一次落盘；节点执行结束（execute 返回前）会强制 flush，
# 因此数据不会只停在内存里。0.4s 是「批量连跑时明显减少写盘、又不会拖太久」的折中。
FLUSH_DEBOUNCE_S = 0.4

# 用户私有数据目录：ComfyUI/user/0DAYE/（插件更新/重装不丢，也不入 git）
USER_DATA_DIR = os.path.join(folder_paths.base_path, "user", "0DAYE")
# 历史持久化目录：每个 history_key 一个文件（只重写变动的那一个桶）
HISTORY_DIR = os.path.join(USER_DATA_DIR, "text_cache_history")
# 旧版单文件（所有桶挤在一个 JSON 里）：启动时自动拆分迁移，迁移后改名保留，不删用户数据
LEGACY_HISTORY_FILE = os.path.join(USER_DATA_DIR, "text_cache_history.json")
LEGACY_MIGRATED_SUFFIX = ".migrated"

# 模块级锁：保护 _HISTORY / _DIRTY 与文件读写（前端路由与执行线程会并发访问）
_LOCK = threading.RLock()
# 「加入」单独一把锁：读文件→判重→追加必须整段串行，否则并发会把两行插成交错/重复
_APPEND_LOCK = threading.RLock()

# 模块级历史缓存：key -> {"texts": [最新在前], "wb": [裸主体, 拼好文本]?}
_HISTORY = {}
# 待落盘的桶（去抖合并写）
_DIRTY = set()
_FLUSH_TIMER = None


def _norm_key(key):
    """history_key 兜底：非法值归 0；-1（自动）在未被前端替换时也归 0 号抽屉。"""
    try:
        key = int(key)
    except (TypeError, ValueError):
        return 0
    return 0 if key < 0 else key


def _norm_history_max(value):
    """history_max 兜底：非法值回落默认，再钳到 [1, MAX_HISTORY_MAX]。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = DEFAULT_HISTORY_MAX
    return max(1, min(n, MAX_HISTORY_MAX))


def _bucket_path(key):
    return os.path.join(HISTORY_DIR, f"{_norm_key(key)}.json")


def _decode_bucket(raw):
    """把桶的 JSON 内容规范成 {"texts": [...], "wb": [...]?}；不认识的内容返回 None。
    兼容两种落盘形态：纯文本列表（旧单文件的简写）与 {"texts": [...], "wb": [...]}。"""
    if isinstance(raw, dict):
        texts = raw.get("texts")
        wb = raw.get("wb")
    else:
        texts, wb = raw, None
    if not isinstance(texts, list):
        return None
    texts = [t for t in texts if isinstance(t, str) and t][:MAX_HISTORY_MAX]
    if not texts:
        return None
    out = {"texts": texts}
    # 回写标记：[裸主体, 拼好后的文本]；texts[0] 必须仍是那一条才有效
    if (isinstance(wb, list) and len(wb) == 2
            and all(isinstance(x, str) and x for x in wb)
            and texts[0] == wb[1]):
        out["wb"] = list(wb)
    return out


def _read_bucket_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return None
    return _decode_bucket(raw)


def _load_all_buckets():
    """启动时按桶目录恢复历史；单个文件缺失/损坏只跳过该桶（不影响节点运行）。"""
    out = {}
    try:
        names = os.listdir(HISTORY_DIR)
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            key = int(name[:-5])
        except ValueError:
            continue  # 非本插件命名的文件（备份等）忽略
        bucket = _read_bucket_file(os.path.join(HISTORY_DIR, name))
        if bucket:
            out[key] = bucket
    return out


def _bucket_payload(bucket):
    """桶的落盘内容；空桶返回 None（对应文件应删除，避免残留空抽屉）。"""
    texts = bucket.get("texts") if isinstance(bucket, dict) else None
    if not texts:
        return None
    data = {"texts": list(texts)}
    wb = bucket.get("wb")
    if isinstance(wb, list) and len(wb) == 2 and texts[0] == wb[1]:
        data["wb"] = list(wb)
    return data


def _write_bucket_locked(key):
    """原子写单个桶（tmp + os.replace，tmp 名带 pid/tid 防并发撞名）。
    空桶删除对应文件。写失败只告警，不影响执行（调用方决定是否吞掉）。"""
    path = _bucket_path(key)
    data = _bucket_payload(_HISTORY.get(_norm_key(key)))
    if data is None:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    os.makedirs(HISTORY_DIR, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _cancel_timer_locked():
    global _FLUSH_TIMER
    timer = _FLUSH_TIMER
    _FLUSH_TIMER = None
    if timer is not None:
        try:
            timer.cancel()
        except Exception:
            pass


def _on_flush_timer():
    global _FLUSH_TIMER
    with _LOCK:
        _FLUSH_TIMER = None
    flush_history()


def flush_history():
    """把待落盘的桶立即写盘（去抖定时器到点 / 节点执行结束 / 清空 / 进程退出前调用）。
    全部操作在锁内完成：只重写这次变动过的桶，其余桶文件不动。"""
    with _LOCK:
        _cancel_timer_locked()
        keys = sorted(_DIRTY)
        _DIRTY.clear()
        for key in keys:
            try:
                _write_bucket_locked(key)
            except Exception as e:
                print(f"[TextCache] 警告：历史写盘失败（key={key}）：{e}")


def _mark_dirty_locked(key):
    """标记桶待落盘并重置去抖定时器：连续多次记录合并成一次写盘。"""
    global _FLUSH_TIMER
    _DIRTY.add(_norm_key(key))
    _cancel_timer_locked()
    timer = threading.Timer(FLUSH_DEBOUNCE_S, _on_flush_timer)
    timer.daemon = True  # 守护线程：不阻塞 ComfyUI 退出
    _FLUSH_TIMER = timer
    timer.start()


def _merge_texts(head, tail):
    """合并两份历史文本：head 在前、tail 去重追加，按硬顶截断。"""
    merged = list(head)
    seen = set(merged)
    for text in tail:
        if text not in seen:
            seen.add(text)
            merged.append(text)
    return merged[:MAX_HISTORY_MAX]


def _migrate_legacy_history():
    """把旧的单文件历史拆分迁移成按桶多文件（启动时调用一次）。

    - 历史不丢：每个 key 合并进对应桶（桶里已有的条目在前，旧文件条目去重追加），
      只做 MAX_HISTORY_MAX 硬顶截断（history_max 是工作流里的参数，加载期拿不到）。
    - 迁移完成后旧文件重命名为 text_cache_history.json.migrated 保留，**不静默删除用户数据**；
      若该名字已存在（例如用户从备份又放回一份旧文件）则追加时间戳区分。
    - 幂等：旧文件不存在时直接返回。
    """
    if not os.path.isfile(LEGACY_HISTORY_FILE):
        return 0
    try:
        with open(LEGACY_HISTORY_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        print(f"[TextCache] 警告：旧历史文件解析失败，跳过迁移（文件原样保留）：{e}")
        return 0
    migrated = 0
    if isinstance(raw, dict):
        with _LOCK:
            for k, v in raw.items():
                try:
                    key = int(k)
                except (TypeError, ValueError):
                    continue
                bucket = _decode_bucket(v)
                if not bucket:
                    continue
                cur = _HISTORY.get(key)
                if cur is None:
                    _HISTORY[key] = bucket
                else:
                    merged = _merge_texts(cur.get("texts") or [], bucket["texts"])
                    cur["texts"] = merged
                    wb = cur.get("wb") or bucket.get("wb")
                    if isinstance(wb, list) and merged and merged[0] == wb[1]:
                        cur["wb"] = list(wb)
                    else:
                        cur.pop("wb", None)
                _DIRTY.add(key)
                migrated += 1
    # 先保证拆分结果落盘，再改名旧文件：中途失败时旧文件仍在，下次启动可重来
    flush_history()
    target = LEGACY_HISTORY_FILE + LEGACY_MIGRATED_SUFFIX
    try:
        if os.path.exists(target):
            target = f"{target}-{time.strftime('%Y%m%d-%H%M%S')}"
        os.replace(LEGACY_HISTORY_FILE, target)
    except OSError as e:
        print(f"[TextCache] 警告：旧历史文件改名失败（数据已迁移，旧文件保留原样）：{e}")
        return migrated
    print(f"[TextCache] 旧历史文件已迁移为按桶文件（{migrated} 个抽屉），"
          f"原文件保留为 {os.path.basename(target)}")
    return migrated


_HISTORY = _load_all_buckets()
_migrate_legacy_history()
# 进程退出前兜底落盘（去抖窗口内的记录不丢）
atexit.register(flush_history)


def history_preview(key):
    """只读查询：某抽屉历史清单（_preview 同款行格式），供前端面板在重启/加载工作流后恢复显示。
    无抽屉或空历史返回 ""（前端显示「暂无历史」）。"""
    with _LOCK:
        texts = _HISTORY.get(_norm_key(key), {}).get("texts") or []
        return _preview(texts) if texts else ""


def clear_history(key):
    """清空指定抽屉的历史（内存+磁盘同步，立即落盘删除该桶文件）。返回是否有内容被清。
    供 __init__ 的 API 路由调用。"""
    key = _norm_key(key)
    with _LOCK:
        existed = bool(_HISTORY.get(key, {}).get("texts"))
        _HISTORY.pop(key, None)
        _DIRTY.discard(key)
        _cancel_timer_locked()
        try:
            _write_bucket_locked(key)
        except Exception as e:
            print(f"[TextCache] 警告：清空历史写盘失败（key={key}）：{e}")
    return existed


def latest_history_text(history_key):
    """只读查询：某抽屉历史最新一条（无则 ""）。供同插件 SaveImageMetadata 静态追溯回退用——
    文本缓存在采样链上游、必先于保存节点执行（拓扑序），同一遍运行内读到的就是本轮实际输出文本；
    上游被静音时读到的是上一轮的冻结文本。只读，不创建空抽屉。"""
    with _LOCK:
        texts = _HISTORY.get(_norm_key(history_key), {}).get("texts") or []
        return texts[0] if texts else ""


def _record(texts, text, cap=DEFAULT_HISTORY_MAX):
    if text and (not texts or texts[0] != text):
        texts.insert(0, text)
        del texts[cap:]
        return True
    return False


def _promote(texts, text, cap=DEFAULT_HISTORY_MAX):
    """把「本次实际用过的文本」提到首条（用过即置顶）。
    - 已在首条：不动，返回 False（重复运行不写盘）
    - 在抽屉其它位置：删掉那一条再插到 0，总数不变（回填旧条目不再产生重复）
    - 抽屉里没有：插到 0 当新条目，按本次 history_max 上限截断
    """
    if not text or (texts and texts[0] == text):
        return False
    if text in texts:
        texts.remove(text)  # 只删第一个匹配
        texts.insert(0, text)
        del texts[cap:]
        return True
    texts.insert(0, text)
    del texts[cap:]
    return True


def _pick(texts, history_index):
    if not texts:
        print("[TextCache] 警告：历史为空，输出空串（请先切到 自动/上游 并跑一次）")
        return ""
    idx = max(0, min(int(history_index), len(texts) - 1))
    return texts[idx]


def _split_terms(text):
    """触发词文本切项：英文逗号/中文逗号/换行分隔，strip 后去空项。
    LoraManager 的 trigger_words 用 ",, " 连接多组词，连续逗号产生的空项在此自然丢弃。"""
    if not isinstance(text, str) or not text:
        return []
    return [t.strip() for t in re.split(r"[,，\r\n]+", text) if t.strip()]


def _compose(body, prefix="", trigger_text=""):
    """把「手动 prefix 框 + 动态 trigger_text 端口」的触发词保序去重后，拼到主体段首。

    顺序：手动框词在前（用户显式控制优先），动态端口词在后；统一用 ", " 连接，恒居段首
    （CLIP 位置注意力前段权重高）。主体已以该前缀开头时（典型：历史回填写入的是旧拼接全文）
    不重复拼接，直接返回主体。
    """
    body = body or ""
    terms, seen = [], set()
    for term in _split_terms(prefix) + _split_terms(trigger_text):
        if term not in seen:
            seen.add(term)
            terms.append(term)
    if not terms:
        return body
    head = ", ".join(terms)
    if body == head or body.startswith(head + ","):
        return body
    return head + ", " + body if body else head


def _preview(texts):
    if not texts:
        return "(历史为空)"
    # 每行一条完整文本：换行用 ⏎ 占位（前端面板解析回原文）；无截断，悬停可看全文
    return "\n".join(
        f"{i}. {t.replace(chr(10), '⏎').replace(chr(13), '')}"
        for i, t in enumerate(texts)
    )


def _one_line(text):
    """把文本压成一行（换行→空格、去首尾空白）：保证「加入」写进 txt 的是一行一条、不留空行。"""
    return re.sub(r"\s*[\r\n]+\s*", " ", str(text or "")).strip()


def resolve_append_path(raw_path):
    """解析「加入」目标 txt 路径 → 绝对路径。非法输入抛 ValueError（消息可直接展示给用户）。

    支持三种写法：绝对路径、相对 ComfyUI `output` 目录的路径、`%USERPROFILE%` / `$VAR` / `~` 展开。
    路径末尾带分隔符或指向已存在的目录一律视为非法（本按钮只写文件）。
    """
    if raw_path is None:
        raw_path = ""
    if not isinstance(raw_path, str):
        raw_path = str(raw_path)
    raw = raw_path.strip()
    if not raw:
        raise ValueError("路径为空：请先在节点参数「加入文件路径」中填写 txt 文件路径")
    if "\x00" in raw:
        raise ValueError("路径非法：包含空字符")
    path = os.path.expanduser(os.path.expandvars(raw)).strip()
    if not path:
        raise ValueError("路径为空：环境变量展开后为空，请检查写法")
    if path.endswith(("/", "\\")):
        raise ValueError(f"路径是目录（以分隔符结尾），请填写 txt 文件：{path}")
    if not os.path.isabs(path):
        path = os.path.join(folder_paths.get_output_directory(), path)
    return os.path.abspath(path)


def append_line_to_txt(raw_path, text):
    """把一条文本**追加**到 txt（永不覆盖、永不截断），按行精确比较去重（忽略首尾空白）。

    返回 (status, message)，status ∈ {"appended", "exists", "error"}；message 可直接展示：
      - appended：已追加（message 带最终绝对路径）
      - exists  ：该行已存在，跳过（message 带路径）
      - error   ：路径为空/非法、路径是目录、目录不存在、文件被占用/无权限、非 UTF-8 等
    目录不存在时**不自动创建**（拼错路径时避免在磁盘上生成一堆空目录），改为明确报错。
    """
    line = _one_line(text)
    if not line:
        return "error", "文本为空，未写入"
    try:
        path = resolve_append_path(raw_path)
    except ValueError as e:
        return "error", str(e)
    except Exception as e:
        return "error", f"路径解析失败：{e}"
    if os.path.isdir(path):
        return "error", f"路径是目录，不是 txt 文件：{path}"
    parent = os.path.dirname(path) or "."
    if not os.path.isdir(parent):
        return "error", f"目录不存在：{parent}（不会自动创建，请先建好目录或改用已有目录）"
    # 读→判重→追加整段串行：并发点两次「加入」不会写出重复行或交错行
    with _APPEND_LOCK:
        existed = False
        need_newline = False
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    raw = f.read()
            except PermissionError:
                return "error", f"文件被占用或没有读取权限：{path}"
            except OSError as e:
                return "error", f"读取文件失败：{path}（{e}）"
            if raw:
                try:
                    content = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    return "error", f"文件不是 UTF-8 编码，无法按行判重（请另存为 UTF-8）：{path}"
                existed = any(ln.strip() == line for ln in content.splitlines())
                need_newline = not content.endswith(("\n", "\r"))
        if existed:
            return "exists", f"已存在，跳过：{path}"
        try:
            # mode="a" 只追加；文件不存在时自动创建。newline="\n" 避免 Windows 下写成 CRLF
            with open(path, "a", encoding="utf-8", newline="\n") as f:
                f.write(("\n" if need_newline else "") + line + "\n")
        except PermissionError:
            return "error", f"文件被占用或没有写入权限：{path}"
        except IsADirectoryError:
            return "error", f"路径是目录，不是 txt 文件：{path}"
        except OSError as e:
            return "error", f"写入失败：{path}（{e}）"
    return "appended", f"已追加到 {path}"


class TextCacheWithHistory(io.ComfyNode):
    """文本缓存与历史回溯 v4：自动判定（覆盖→直通→历史）+ 触发词前缀拼接，按 key 隔离，
    每抽屉条数由 history_max 决定（默认 100，1–1000，先进先出）。"""

    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="TextCacheWithHistory",
            display_name="Text Cache",
            category="0DAYE",
            # 【勿给下面三个文本框加 socketless=True】（2026-10-19 实测 + 前端 bundle 反编译证实）：
            # 前端「建端口」读的是 widget.options.socketless——多行文本框的 options 由 addMultilineWidget
            # 构造，只含 getValue/setValue/minNodeSize，根本拿不到该标记 → 前端照样 addInput() 建出端口；
            # 而「渲染端口」读的是节点定义里的 spec.socketless → 给该端口打上 pointer-events-none invisible。
            # 两个数据源不一致的后果：端口「已存在但隐形且不可点」，并且一旦接线，前端按 byConnection
            # 抑制掉整个文本框控件 → 文本框与端口一起消失、还断不开（表现为节点界面错乱、控件被吞）。
            # 去掉 socketless 后接线即标准端口模式（端口可见、带标签、可断开），对执行逻辑零影响。
            inputs=[
                io.String.Input(
                    "text",
                    optional=True,      # 必留：required 输入未连线会被校验拒绝（required_input_missing），optional 才能「不接线/只跑历史」
                    force_input=True,   # 只保留连线端口（绿色圆点），不生成文本框；该端口专接上游 LLM
                    # 端口位置说明：前端渲染顺序 = required 组在前、optional 组在后，
                    # 故 text 端口在其它控件下方（左下角），无法再置顶（置顶需脆弱 JS 重排，不做）。
                    # 上游被静音（Ctrl+M）时执行器传 None → execute 里兜底为 ""。手动输入请用 override_text 文本框。
                    tooltip="接上游 LLM 的文本输出（STRING 线，仅端口无文本框）。上游组被静音（Ctrl+M）时收不到数据 → 自动切到历史",
                ),
                io.String.Input(
                    "trigger_text",
                    optional=True,      # 同 text：不接线/加载器静音都不能导致执行失败
                    force_input=True,   # 纯端口无文本框，专接 LoraManager 等加载器的 trigger_words
                    tooltip=(
                        "动态触发词（STRING 线，仅端口）：接 LoraManager 等加载器的 trigger_words 输出，"
                        "只含 active 开启的 LoRA 的词；与手动 prefix 合并去重后拼在段首。未接/静音时忽略"
                    ),
                ),
                io.Boolean.Input(
                    "prefix_switch",
                    default=False,
                    label_on="前缀开",
                    label_off="前缀关",
                    tooltip=(
                        "手动 prefix 文本框的开关。"
                        "关闭时手动前缀不再拼入输出；trigger_text 动态端口不受影响。"
                        "开关值随工作流保存。"
                    ),
                ),
                io.String.Input(
                    "prefix",
                    multiline=True,
                    default="",
                    # 常显（不再随开关收起）：隐藏 DOM 文本框会导致排队时取值丢失
                    tooltip=(
                        "触发词前缀（手动，逗号或换行分隔多个）：开关开启时拼在最终输出段首，与模式无关；"
                        "可随时增删改，冻结 override_text 后改这里也立即生效（面板「清空上框」一键清空）。"
                        "关闭 prefix_switch 时不参与拼接。"
                    ),
                ),
                io.String.Input(
                    "override_text",
                    multiline=True,
                    default="",
                    tooltip="手动覆盖：非空时优先输出并记入历史；清空恢复上游（面板标题栏「清空下框」按钮可一键清空）",
                ),
                io.Combo.Input(
                    "mode",
                    options=["自动", "上游", "历史"],
                    default="自动",
                    advanced=True,
                    tooltip="自动：override_text 非空→输出它；否则上游 text 非空→直通；否则（上游被静音/未接）→输出历史[history_index]。上游：无条件输出上游。历史：无条件输出历史",
                ),
                io.Int.Input(
                    "history_key",
                    default=-1,
                    min=-1,
                    max=999999,
                    advanced=True,
                    tooltip="-1=自动：前端在节点创建时写入当前节点实例编号，每个节点历史互相独立；填相同数字则共享同一份历史",
                ),
                io.Int.Input(
                    "history_index",
                    default=0,
                    min=0,
                    # 静态上限按 MAX_HISTORY_MAX 给（schema 在定义期拿不到工作流里的 history_max 值）；
                    # 前端 text_cache_core.js 会按当前 history_max 把该控件 options.max 动态收紧到 history_max-1，
                    # 后端 _pick/_record 也按本次 history_max 钳制，故中间值不会越界。
                    max=MAX_HISTORY_MAX - 1,
                    advanced=True,
                    tooltip=(
                        "历史模式下输出第几条历史：0=最近一条，1=前一条……"
                        f"（上限随 history_max 动态变化，默认 {DEFAULT_HISTORY_MAX} 条、最多 {MAX_HISTORY_MAX} 条）"
                    ),
                ),
                # —— 以下两个参数必须追加在 schema 末尾 ——
                # ComfyUI 的 widgets_values 按位置存储：插在中间会让现有工作流的全部参数错位。
                io.Int.Input(
                    "history_max",
                    default=DEFAULT_HISTORY_MAX,
                    min=1,
                    max=MAX_HISTORY_MAX,
                    step=1,
                    advanced=True,
                    tooltip=(
                        f"本节点历史最多保留多少条（默认 {DEFAULT_HISTORY_MAX}，范围 1–{MAX_HISTORY_MAX}，步长 1）。"
                        "超出后按先进先出丢弃最旧的；调小后下一次运行即按新上限裁剪。"
                        "history_index 的可选上限、面板分页条数都跟着它变化"
                    ),
                ),
                io.String.Input(
                    "append_txt_path",
                    default="",
                    tooltip=(
                        "面板「加入」按钮的追加目标 txt 文件：支持绝对路径、相对 ComfyUI output 目录的路径、"
                        "%USERPROFILE% 等环境变量。文件不存在会自动创建，目录不存在则报错（不自动建目录）；"
                        "始终追加、绝不覆盖或截断，按行去重（忽略首尾空白，已存在则跳过）"
                    ),
                ),
            ],
            outputs=[
                io.String.Output(
                    "text",
                    display_name="text",
                    tooltip="输出文本：触发词前缀（prefix 框 + trigger_text 端口，去重）拼在段首 + 模式决定的主体（覆盖/上游/历史）",
                ),
                io.String.Output(
                    "history_list",
                    display_name="history_list",
                    tooltip="当前历史清单（编号+完整文本，⏎=换行），供节点面板/预览查看",
                ),
            ],
            description=(
                "文本缓存/上游/历史：自动判定（覆盖文本→上游直通→历史兜底）；"
                "触发词前缀（手动 prefix 框 + trigger_text 动态端口）恒拼段首、保序去重；"
                "按 history_key 隔离，每抽屉条数由 history_max 决定（默认 100，可调 1–1000，先进先出）；"
                "历史按抽屉分文件持久化，重启保留；面板「加入」可把某条文本追加到指定 txt。"
            ),
        )

    @classmethod
    def execute(cls, mode, text=None, trigger_text=None, override_text="",
                prefix_switch=False, prefix="", history_key=-1, history_index=0,
                history_max=DEFAULT_HISTORY_MAX, append_txt_path=""):
        # append_txt_path 只在面板「加入」按钮（HTTP 路由 append_line_to_txt）里使用，执行期不读写文件；
        # 这里接收它是为了 widget 值随工作流走（ComfyUI 会把所有控件值当 kwargs 传入）。
        # text / trigger_text 都是 optional 输入：未连线时执行器根本不传该 kwarg（必须有默认值），
        # 上游被静音时传 None；两种「空」统一兜底为 ""。
        if text is None:
            text = ""
        if trigger_text is None:
            trigger_text = ""
        if override_text is None:
            override_text = ""
        if prefix is None:
            prefix = ""
        # prefix_switch 关闭时手动 prefix 不参与拼接
        if not prefix_switch:
            prefix = ""

        # 本次运行的抽屉上限：非法值回落默认、再钳到 [1, MAX_HISTORY_MAX]
        cap = _norm_history_max(history_max)
        key = _norm_key(history_key)
        # 整段读改写都在锁内：面板路由（清空/查询）与执行线程并发时不会读到半截状态
        with _LOCK:
            bucket = _HISTORY.setdefault(key, {"texts": []})
            texts = bucket["texts"]
            # 把 history_max 调小后，即使本轮没有新增内容也要按新上限裁掉多余条目
            dirty = len(texts) > cap
            if dirty:
                del texts[cap:]

            # 模式只决定「主体」；触发词前缀在主体确定后统一拼
            record = False  # 新主体是否需要入历史（自动①②/上游非空）
            used_history = False  # 主体是否取自历史条目（自动③ / 显式历史模式）→ 用过即置顶
            body_from_wb = False  # 主体是否由 wb 还原出的裸主体（首条回写产物）
            if mode == "上游":
                body = text
                record = bool(text)
            elif mode == "历史":
                body = _pick(texts, history_index)
                used_history = True
            else:  # "自动" 及未知值兜底（旧值 auto/直通/手动 等一律走自动判定，安全）
                if override_text:
                    body = override_text
                    record = bool(override_text)
                elif text:
                    body = text
                    record = bool(text)
                else:
                    body = _pick(texts, history_index)
                    used_history = True
                    # 本条是之前回写过的「裸主体 + 旧前缀」：必须换回裸主体再拼，
                    # 否则改前缀后会叠成 "新前缀, 旧前缀, 主体"
                    if history_index == 0:
                        wb = bucket.get("wb")
                        if wb and texts and texts[0] == wb[1]:
                            body = wb[0]
                            body_from_wb = True

            # 历史记的是拼接后的完整文本：保存节点历史回退同遍即可读到含触发词的最终 prompt
            out_text = _compose(body, prefix, trigger_text)
            if used_history:
                changed = _promote(texts, out_text, cap)  # 用过即置顶：含回放旧条目，不产生重复
            elif record:
                # 回填旧条目（override_text 命中已有文本）改为提升而非插重复；新文本才新增
                changed = (_promote(texts, out_text, cap) if out_text in texts
                           else _record(texts, out_text, cap))
            else:
                changed = False
            if changed:
                # wb 只描述首条，且只在主体确定是裸文本时登记：
                #   ① 未追加新前缀（out_text == body，含前缀关闭/前缀已在段首被早退）；
                #   ② 主体由 wb 还原（裸主体 + 新前缀）。
                # 其余（给来历不明的旧条目追加了新前缀）一律清空，避免下次错误还原。
                if body and (out_text == body or body_from_wb):
                    bucket["wb"] = [body, out_text]  # 记下裸主体，供下次换前缀时还原
                else:
                    bucket.pop("wb", None)
                dirty = True
            if dirty:
                # 只标脏 + 去抖：连续多次记录合并成一次落盘，且只重写这一个桶文件
                _mark_dirty_locked(key)
            hist_list = _preview(texts)
        # 节点执行结束：强制落盘（去抖只用于合并连续记录，执行结束时数据必须已在磁盘上）
        flush_history()

        # 关键：必须带 ui 返回，否则后端 len(output_ui)>0 不成立 → 不广播 executed
        # 事件 → 前端历史面板永远收不到刷新数据。ui 的值必须是列表（后端会按可迭代展开）。
        ui = {"text": [out_text], "history_list": [hist_list]}
        if used_history:
            # 用过即置顶会让「编号→文本」漂移（index=4 的那条已到 0 号位）。
            # 回传 0 让前端把 history_index 控件同步归零，下一轮仍指向同一条文本。
            # 上游/自动②/回填路径不参与置顶，不带该键（前端因此不改控件）。
            ui["history_index"] = [0]
        return io.NodeOutput(out_text, hist_list, ui=ui)
