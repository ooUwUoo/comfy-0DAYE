# -*- coding: utf-8 -*-
"""TextCacheWithHistory 离线回归（不需要启动 ComfyUI）。

运行：python test_text_cache.py   （便携版：F:\\ComfyUI_windows_portable\\python_embeded\\python.exe）
只桩 folder_paths 与 comfy_api.latest.io，直接按文件加载 text_cache.py；历史目录落在临时目录，
不碰真实的 user/0DAYE。全部 PASS 时退出码 0。

覆盖：历史只存主体（不含触发词）、触发词每次运行重拼（回填/换 LoRA/调顺序/减词/关词）、
last=最近一次实际输出（SaveImageMetadata 兜底读它）、用过即置顶与 ui.history_index 回传、
按桶持久化（含 last、不含已废弃的 wb）、旧桶兼容、history_max 裁剪、清空历史。
"""
import importlib.util
import json
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="tc_test_")

# ---- folder_paths 桩 ----
_stub = types.ModuleType("folder_paths")
_stub.base_path = TMP
_stub.get_output_directory = lambda: os.path.join(TMP, "output")
sys.modules["folder_paths"] = _stub


# ---- comfy_api.latest.io 桩（节点执行只需要 NodeOutput，schema 相关只求能被调用）----
class _NodeOutput:
    def __init__(self, *values, ui=None):
        self.values = values
        self.ui = ui


class _ComfyNode:
    pass


class _Input:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs


class _Spec:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs


class _String(_Spec):
    Input = _Input
    Output = _Spec


class _Combo(_Spec):
    Input = _Input


io = types.SimpleNamespace(
    ComfyNode=_ComfyNode, Schema=_Spec, NodeOutput=_NodeOutput,
    String=_String, Boolean=_Combo, Combo=_Combo, Int=_Combo)
latest = types.ModuleType("comfy_api.latest")
latest.io = io
comfy_api = types.ModuleType("comfy_api")
comfy_api.latest = latest
sys.modules["comfy_api"] = comfy_api
sys.modules["comfy_api.latest"] = latest


def load_module():
    spec = importlib.util.spec_from_file_location(
        "text_cache_under_test", os.path.join(HERE, "text_cache.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tc = load_module()

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))


def run(**kw):
    """执行一次节点；未传的 optional 输入按执行器行为不传（静音时才传 None）。"""
    kw.setdefault("mode", "自动")
    kw.setdefault("override_text", "")
    kw.setdefault("prefix_switch", False)
    kw.setdefault("prefix", "")
    kw.setdefault("history_key", 7)
    kw.setdefault("history_index", 0)
    kw.setdefault("history_max", 100)
    kw.setdefault("append_txt_path", "")
    out = tc.TextCacheWithHistory.execute(**kw)
    return out.values[0], out.values[1], out.ui


def texts(key=7):
    return tc._HISTORY.get(key, {}).get("texts")


KEY = 7
PATH = os.path.join(tc.HISTORY_DIR, f"{KEY}.json")

# ---- 1. 上游 + 触发词：输出含触发词，历史只存主体，last 记完整输出 ----
t, _, _ = run(mode="上游", text="a cat", trigger_text="T1,, T2")
check("上游输出 = 触发词 + 主体", t == "T1, T2, a cat", t)
check("历史只存主体（不含触发词）", texts() == ["a cat"], str(texts()))
check("last = 最近一次实际输出", tc.latest_history_text(KEY) == "T1, T2, a cat", tc.latest_history_text(KEY))

# ---- 2. 回填后换 LoRA：旧触发词不残留 ----
t, _, _ = run(override_text=texts()[0], trigger_text="U1")
check("回填 + 换 LoRA：只有新触发词", t == "U1, a cat", t)
check("回填旧条目不新增历史", texts() == ["a cat"], str(texts()))

# ---- 3. 调换 LoRA 顺序：不叠成两遍 ----
t, _, _ = run(override_text="a cat", trigger_text="T2,, T1")
check("调换顺序不重复", t == "T2, T1, a cat", t)

# ---- 4. 减少 LoRA：被关掉的词不残留 ----
t, _, _ = run(override_text="a cat", trigger_text="T1")
check("减词不残留", t == "T1, a cat", t)

# ---- 5. 全部关掉 / 手动前缀 ----
t, _, _ = run(override_text="a cat")
check("关掉触发词 = 纯主体", t == "a cat", t)
t, _, _ = run(override_text="a cat", prefix_switch=True, prefix="P1", trigger_text="T1,, P1")
check("手动前缀在前 + 去重", t == "P1, T1, a cat", t)

# ---- 6. 自动③（上游静音）与显式历史：按当前触发词重拼 + 用过即置顶 ----
run(mode="上游", text="a dog", trigger_text="T1")
run(mode="上游", text="a bird", trigger_text="T1")
check("新文本新增到首条", texts() == ["a bird", "a dog", "a cat"], str(texts()))
t, _, ui = run(mode="历史", history_index=2, trigger_text="Z9")
check("显式历史按当前触发词重拼", t == "Z9, a cat", t)
check("用过即置顶且不重复", texts() == ["a cat", "a bird", "a dog"], str(texts()))
check("ui 回传 history_index=0", ui.get("history_index") == [0], str(ui))
check("显式历史后 last 同步更新", tc.latest_history_text(KEY) == "Z9, a cat")
t, _, ui = run(trigger_text=None)  # 上游静音：text 未传
check("自动③ 用当前触发词（此处为空）", t == "a cat", t)
check("自动③ 带 ui.history_index", ui.get("history_index") == [0], str(ui))

# ---- 7. 持久化：文件含 last、不含 wb；重新加载可恢复 ----
tc.flush_history()
data = json.load(open(PATH, encoding="utf-8"))
check("落盘含 last", data.get("last") == "a cat", str(data))
check("落盘不含 wb", "wb" not in data, str(data))
tc2 = load_module()
check("重载后历史恢复", tc2._HISTORY[KEY]["texts"] == ["a cat", "a bird", "a dog"], str(tc2._HISTORY.get(KEY)))
check("重载后 last 恢复", tc2.latest_history_text(KEY) == "a cat", tc2.latest_history_text(KEY))

# ---- 8. 旧桶兼容：texts 为拼接全文 + wb 标记 ----
LEGACY_KEY = 8
os.makedirs(tc2.HISTORY_DIR, exist_ok=True)
with open(os.path.join(tc2.HISTORY_DIR, f"{LEGACY_KEY}.json"), "w", encoding="utf-8") as f:
    json.dump({"texts": ["T1, old body", "plain"], "wb": ["old body", "T1, old body"]}, f)
tc3 = load_module()
check("旧桶 wb 被忽略", "wb" not in tc3._HISTORY[LEGACY_KEY], str(tc3._HISTORY.get(LEGACY_KEY)))
check("旧桶无 last → 退回历史首条", tc3.latest_history_text(LEGACY_KEY) == "T1, old body")
t = tc3.TextCacheWithHistory.execute(
    mode="历史", history_key=LEGACY_KEY, history_index=0, trigger_text="T1",
    override_text="", prefix_switch=False, prefix="", history_max=100, append_txt_path="").values[0]
check("旧条目触发词未变 → 不重复拼接", t == "T1, old body", t)
tc3.flush_history()
data = json.load(open(os.path.join(tc3.HISTORY_DIR, f"{LEGACY_KEY}.json"), encoding="utf-8"))
check("旧桶重写后 wb 丢弃、last 写入", "wb" not in data and data.get("last") == "T1, old body", str(data))

# ---- 9. history_max 调小 → 裁剪并落盘；清空历史删文件 ----
t, h, _ = run(history_max=2)
check("history_max 调小即裁剪", texts() == ["a cat", "a bird"], str(texts()))
tc.flush_history()
check("裁剪结果已落盘", len(json.load(open(PATH, encoding="utf-8"))["texts"]) == 2)
check("history_list 编号清单", h.startswith("0. a cat"), h)
tc.clear_history(KEY)
check("清空历史删文件", not os.path.exists(PATH) and texts() is None, str(texts()))

failed = [n for n, ok in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} PASS" + (f"，失败：{failed}" if failed else ""))
sys.exit(1 if failed else 0)
