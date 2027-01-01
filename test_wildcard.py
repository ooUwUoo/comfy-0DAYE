# -*- coding: utf-8 -*-
"""TextWildcardProcessor 离线回归（不需要启动 ComfyUI）。

运行：python test_wildcard.py   （便携版：F:\\ComfyUI_windows_portable\\python_embeded\\python.exe）
只桩 folder_paths，直接按文件加载 wildcard_engine.py；状态/词库/LoRA 全部落在临时目录，
不碰真实的 user/0DAYE 与 models/loras。全部 PASS 时退出码 0。

覆盖：基础语法与计数、.wildcard 扩展名、LoRA 名字解析与清单内容指纹、自定义列表、
触发词（来源优先级/tags 红线/嵌套字段/每LoRA一行分组）、派发游标（0 固化/逐条推进/
断点续跑）、dry_run 严格只读、执行缓存指纹覆盖、批次进度全量统计。
"""
import importlib.util
import json
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="wc_test_")
USER = os.path.join(TMP, "user", "0DAYE")
WCDIR = os.path.join(USER, "wildcards")
LORAS = os.path.join(TMP, "models", "loras")
os.makedirs(WCDIR)
os.makedirs(LORAS)

# ---- folder_paths 桩（引擎唯一的 ComfyUI 依赖）----
_stub = types.ModuleType("folder_paths")
_stub.base_path = TMP
_stub.folder_names_and_paths = {"loras": ([LORAS], {".safetensors"})}
_LORA_FILES = []
_stub.get_filename_list = lambda kind: list(_LORA_FILES)
_stub.get_full_path = lambda kind, name: (
    os.path.join(LORAS, name) if os.path.isfile(os.path.join(LORAS, name)) else None)
sys.modules["folder_paths"] = _stub

_spec = importlib.util.spec_from_file_location(
    "wildcard_engine", os.path.join(HERE, "wildcard_engine.py"))
eng = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(eng)

# 状态与目录全部指向临时目录（模块级常量在调用时读取，改这里即可）
eng.USER_DATA_DIR = USER
eng._STATE_FILE = os.path.join(USER, "wildcard_state.json")
eng._ROOTS_FILE = os.path.join(USER, "wildcard_roots.json")
eng._ROOTS_TXT_FILE = os.path.join(USER, "wildcard_roots.txt")
eng._USER_WILDCARD_DIR = WCDIR
eng._PLUGIN_WILDCARD_DIR = os.path.join(TMP, "plugin_wildcards")
eng._BATCH_SNAP_FILE = os.path.join(USER, "wildcard_batches.json")

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))


def wfile(rel, text):
    p = os.path.join(WCDIR, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def lfile(name, sidecar=None, content=""):
    open(os.path.join(LORAS, name), "wb").close()
    if sidecar is not None:
        stem = os.path.splitext(name)[0]
        with open(os.path.join(LORAS, stem + sidecar[0]), "w", encoding="utf-8") as f:
            f.write(sidecar[1])


# ================================================================ A 基础语法与计数
wfile("chars.txt", "\n".join(f"line{i}" for i in range(1, 11)))
wfile("sub/extra.wildcard", "wildA\nwildB\n")
wfile("empty.txt", "# 全是注释\n\n")

r = eng.run_node(template="{a|b}, {2$$x|y|z}, {1-3}, 3#__chars__",
                 pick_mode="随机", seed=42, state_key=1)
check("A1 基础语法展开", r["text"] and "__" not in r["text"] and "{" not in r["text"], r["text"])
check("A2 计数 2*10=20", eng.preview_counts("{a|b} __chars__")["combo"] == 20)
r = eng.run_node(template="__chars__", pick_mode="固定", line_index=3, state_key=1)
check("A3 固定序号取第3行", r["text"] == "line3", r["text"])
r = eng.run_node(template="__chars__", pick_mode="固定", line_index=13, state_key=1)
check("A4 固定序号越界循环", r["text"] == "line3", r["text"])
r = eng.run_node(template=r"\{a\|b\}", pick_mode="随机", state_key=1)
check("A5 转义保留原文", r["text"] == "{a|b}", r["text"])
r = eng.run_node(template="__empty__", pick_mode="随机", state_key=1)
check("A6 空词库进报告", "词库无有效行" in r["report"], r["report"])

# ================================================================ B .wildcard 扩展名
check("B1 normalize_key 剥 .wildcard", eng.normalize_key("a/b.wildcard") == "a/b")
check("B2 normalize_key 剥 .txt", eng.normalize_key("a/b.txt") == "a/b")
idx = eng.build_index(force=True)
check("B3 .wildcard 入索引", any(f["key"] == "sub/extra" for f in idx["files"]))
r = eng.run_node(template="__sub/extra__", pick_mode="固定", state_key=2)
check("B4 __引用__ 命中 .wildcard", r["text"] in ("wildA", "wildB"), r["text"])
r = eng.run_node(template="__sub/extra.wildcard__", pick_mode="固定", state_key=2)
check("B5 带扩展名引用也命中", r["text"] in ("wildA", "wildB"), r["text"])

# ================================================================ C LoRA 解析与清单指纹
_LORA_FILES[:] = ["x/a.safetensors", "y/b.safetensors", "z/c.safetensors"]
check("C1 原样解析", eng.resolve_lora_name("x/a.safetensors") == "x/a.safetensors")
check("C2 省略扩展名", eng.resolve_lora_name("x/a") == "x/a.safetensors")
check("C3 只写文件名", eng.resolve_lora_name("a") == "x/a.safetensors")
check("C4 错路径不乱猜", eng.resolve_lora_name("wrong/a") == "wrong/a")
_LORA_FILES[:] = ["x/a.safetensors", "y/NEW.safetensors", "z/c.safetensors"]
check("C5 清单中间项改名索引失效", eng.resolve_lora_name("NEW") == "y/NEW.safetensors",
      eng.resolve_lora_name("NEW"))

# ================================================================ D 自定义列表
items = eng._parse_custom_loras("p.safetensors:0.8, q.safetensors；r\np.safetensors")
check("D1 解析/权重/去重", items == [("p.safetensors", 0.8), ("q.safetensors", None), ("r", None)],
      str(items))
_LORA_FILES[:] = ["p.safetensors", "q.safetensors", "r.safetensors"]
for nm in _LORA_FILES:
    lfile(nm)
plan = eng.plan_lora("自定义列表", "", "", 2, "固定", 1, 1, "固定", 1.0, 0.6, 1.0, "", 0.0,
                     7, 3, 0, custom_text="p.safetensors:0.8, q.safetensors, r.safetensors")
check("D2 固定数量按顺序取前N", [n for n, _ in plan] == ["p.safetensors", "q.safetensors"], str(plan))
check("D3 写死权重优先", plan[0][1] == 0.8 and plan[1][1] == 1.0, str(plan))
plan = eng.plan_lora("自定义列表", "", "", 1, "范围随机", 3, 3, "固定", 1.0, 0.6, 1.0, "", 0.0,
                     7, 3, 0, custom_text="p.safetensors, q.safetensors, r.safetensors")
check("D4 范围随机取N个", len(plan) == 3, str(plan))
check("D5 空列表不挂", eng.plan_lora("自定义列表", "", "", 1, "固定", 1, 1, "固定", 1.0,
                                     0.6, 1.0, "", 0.0, 7, 3, 0, custom_text="") == [])
unk = eng.custom_lora_unknown([("ghost", None)])
check("D6 未知名进报告不静默", unk == ["ghost"], str(unk))

# ================================================================ E 触发词
lfile("p.safetensors", (".trigger.txt", "p1\np2"))
lfile("q.safetensors", (".trigger.txt", "q1\nq2"))
lfile("m.safetensors", (".metadata.json", json.dumps({"trainedWords": ["m1"]})))
lfile("n.safetensors", (".metadata.json", json.dumps({"modelVersions": [{"trainedWords": ["n1"]}]})))
lfile("t.safetensors", (".json", json.dumps({"tags": ["style", "tool"]})))
_LORA_FILES[:] = ["p.safetensors", "q.safetensors", "m.safetensors", "n.safetensors", "t.safetensors"]
check("E1 trigger.txt 优先", eng.lora_trigger_words("p.safetensors")["words"] == ["p1", "p2"])
check("E2 metadata 顶层 trainedWords", eng.lora_trigger_words("m.safetensors")["words"] == ["m1"])
check("E3 列表内 trainedWords（modelVersions[]）",
      eng.lora_trigger_words("n.safetensors")["words"] == ["n1"])
check("E4 只有 tags 不拼任何词（红线）", eng.lora_trigger_words("t.safetensors")["words"] == [])
check("E5 省略扩展名也能查触发词", eng.lora_trigger_words("p")["words"] == ["p1", "p2"])
r = eng.run_node(template="body text", pick_mode="固定", state_key=3,
                 lora_mode="自定义列表", lora_custom="p.safetensors, q.safetensors",
                 lora_count=2, lora_trigger_layout="每 LoRA 一行")
check("E6 每LoRA一行=按LoRA分组(2行)+正文换行",
      r["text"] == "p1, p2\nq1, q2\nbody text <lora:p:1.0> <lora:q:1.0>", repr(r["text"]))
r = eng.run_node(template="body text", pick_mode="固定", state_key=3,
                 lora_mode="自定义列表", lora_custom="p.safetensors, q.safetensors",
                 lora_count=2, lora_trigger_layout="整段一行")
check("E7 整段一行", r["text"] == "p1, p2, q1, q2, body text <lora:p:1.0> <lora:q:1.0>",
      repr(r["text"]))
r = eng.run_node(template="body text", pick_mode="固定", state_key=3,
                 lora_mode="自定义列表", lora_custom="p.safetensors", lora_count=1,
                 lora_trigger_switch=False)
check("E8 关掉开关不拼词但保留标签", r["text"] == "body text <lora:p:1.0>", repr(r["text"]))
r = eng.run_node(template="body text", pick_mode="固定", state_key=3,
                 lora_mode="自定义列表", lora_custom="p.safetensors", lora_count=1,
                 trigger_text="p2,, port1")
check("E9 端口词去重保序拼段首", r["text"].startswith("p1, p2, port1, body text"), repr(r["text"]))

# ================================================================ F 派发游标
eng.reset_state(7)
# F1 固化 0 必须被尊重（真实游标先推到 5 模拟「别处推进」）
eng.get_store().bump_seq("7:wc:chars", 5)
r = eng.run_node(template="__chars__", pick_mode="全部(批量)", max_tasks=3, state_key=7,
                 dispatch_mode=True, dispatch_index=0, dispatch_cursor=0)
check("F1 固化游标0不被当未设置", r["text"] == "line1", r["text"])
check("F1b 别处已推进的游标不被回卷", eng.get_store().get_seq("7:wc:chars") == 5)
# F2 逐条推进：干净批次 3 条派发完成后游标=3（起点0）
eng.reset_state(7)
for i in (0, 1, 2):
    eng.run_node(template="__chars__", pick_mode="全部(批量)", max_tasks=3, state_key=7,
                 dispatch_mode=True, dispatch_index=i, dispatch_cursor=0)
check("F2 派发逐条推进游标=3", eng.get_store().get_seq("7:wc:chars") == 3,
      str(eng.get_store().get_seq("7:wc:chars")))
# F3 第二批从断点继续（固化=当前游标3）
r = eng.run_node(template="__chars__", pick_mode="全部(批量)", max_tasks=3, state_key=7,
                 dispatch_mode=True, dispatch_index=0, dispatch_cursor=3)
check("F3 下一批从断点继续", r["text"] == "line4", r["text"])
# F4 只前进不后退：旧批重放（固化0、序号0）不回卷游标
cur = eng.get_store().get_seq("7:wc:chars")
eng.run_node(template="__chars__", pick_mode="全部(批量)", max_tasks=3, state_key=7,
             dispatch_mode=True, dispatch_index=0, dispatch_cursor=0)
check("F4 旧批重放不回卷游标", eng.get_store().get_seq("7:wc:chars") == cur)
# F5 非派发批量 +N
eng.reset_state(8)
eng.run_node(template="__chars__", pick_mode="全部(批量)", max_tasks=3, state_key=8)
check("F5 非派发批量游标+3", eng.get_store().get_seq("8:wc:chars") == 3)
# F6 报告游标是推进后的值（前端靠它固化下一批）
r = eng.run_node(template="__chars__", pick_mode="全部(批量)", max_tasks=3, state_key=8,
                 dispatch_mode=True, dispatch_index=0, dispatch_cursor=3)
check("F6 报告游标=推进后(4)", "游标 4" in r["report"], r["report"])
check("F7 报告本批仍是整批条数(3)", "本批 3" in r["report"], r["report"])

# ================================================================ G dry_run 严格只读
eng.reset_state(9)
eng.run_node(template="__chars__", pick_mode="固定", state_key=9)
last_before = eng.last_text(9)
state_before = open(eng._STATE_FILE, "r", encoding="utf-8").read()
eng.run_node(template="PREVIEW_ONLY", pick_mode="随机", state_key=9, dry_run=True)
check("G1 dry_run 不改写 last", eng.last_text(9) == last_before)
check("G2 dry_run 不落盘", open(eng._STATE_FILE, "r", encoding="utf-8").read() == state_before)
eng.run_node(template="__chars__", pick_mode="全部(批量)", max_tasks=3, state_key=9, dry_run=True)
check("G3 dry_run 批量不推进游标", eng.get_store().get_seq("9:wc:chars") == 0)

# ================================================================ H 指纹覆盖
base = dict(template="__chars__", pick_mode="随机", seed=1, state_key=7,
            lora_mode="目录随机", lora_dir="", lora_count=1)
FP_PAIRS = [
    ("H1 权重模式/上下限", dict(lora_weight_mode="范围随机", lora_weight_min=0.2, lora_weight_max=0.4),
     dict(lora_weight_mode="范围随机", lora_weight_min=0.9, lora_weight_max=1.5)),
    ("H2 触发词开关", dict(lora_trigger_switch=True), dict(lora_trigger_switch=False)),
    ("H3 LoRA种子偏移", dict(lora_seed_offset=0), dict(lora_seed_offset=5)),
    ("H4 权重抖动", dict(lora_weight_jitter=0.0), dict(lora_weight_jitter=0.3)),
    ("H5 数量模式/范围", dict(lora_count_mode="范围随机", lora_count_min=1, lora_count_max=1),
     dict(lora_count_mode="范围随机", lora_count_min=3, lora_count_max=5)),
    ("H6 CLIP权重", dict(lora_clip_weight=-1.0), dict(lora_clip_weight=0.8)),
    ("H7 触发词排版", dict(lora_trigger_layout="整段一行"), dict(lora_trigger_layout="每 LoRA 一行")),
    ("H8 触发词分隔符", dict(lora_trigger_sep=", "), dict(lora_trigger_sep=" / ")),
    ("H9 多权重列表", dict(lora_weight_mode="多权重列表", lora_weights="0.5,0.7"),
     dict(lora_weight_mode="多权重列表", lora_weights="1.2,1.4")),
    ("H10 派发模式", dict(dispatch_mode=False), dict(dispatch_mode=True)),
    ("H11 派发起始游标", dict(dispatch_mode=True, dispatch_cursor=0),
     dict(dispatch_mode=True, dispatch_cursor=3)),
    ("H12 动态触发词端口", dict(trigger_text="a"), dict(trigger_text="b")),
    ("H13 自定义列表内容", dict(lora_custom="p"), dict(lora_custom="q")),
]
for name, a, b in FP_PAIRS:
    check(name, eng.fingerprint(**base, **a) != eng.fingerprint(**base, **b))
check("H14 同参数指纹稳定", eng.fingerprint(**base) == eng.fingerprint(**base))
check("H15 模板变化指纹变化",
      eng.fingerprint(**base) != eng.fingerprint(**dict(base, template="__chars__ x")))

# ================================================================ I 批次进度全量统计
class _FakeQueue:
    def __init__(self):
        self.queue = []
        self.currently_running = {}
        self.history = {}


q = _FakeQueue()
ids = [f"pid-{i}" for i in range(600)]
for pid in ids[:500]:
    q.history[pid] = {}
res = eng.batch_progress(q, "batch-x", ids, None)
check("I1 600条批次done全量统计(500)", res["doneCount"] == 500, str(res["doneCount"]))

# ================================================================ 汇总
fails = [n for n, ok in RESULTS if not ok]
print(f"\n==== {len(RESULTS)} 项，PASS {len(RESULTS) - len(fails)}，FAIL {len(fails)} ====")
for n in fails:
    print("  FAIL:", n)
sys.exit(1 if fails else 0)