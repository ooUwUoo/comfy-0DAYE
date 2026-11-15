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
  - 每抽屉最多 HISTORY_MAX（50）条；「本次实际用过的文本」一律置顶（`_promote`）：
    回放旧条目（自动③索引>0 / 显式历史模式 / 回填后运行）会移到 0 号位，整抽屉去重、
    总数不增，因此不会产生重复条目；只有全新文本才新增（`_record`）。
  - 自动③ 给旧条目拼上新前缀时记 wb=[裸主体, 拼好文本]，下次换前缀先还原裸主体，避免叠前缀。
  - 持久化到 ComfyUI/user/0DAYE/text_cache_history.json（新增条目/清空时原子写盘），重启自动恢复；
    面板标题栏「清空历史」按钮经 API 路由清当前节点抽屉（内存+磁盘同步）。
"""

import json
import os
import re

import folder_paths
from comfy_api.latest import io

HISTORY_MAX = 50

# 用户私有数据目录：ComfyUI/user/0DAYE/（插件更新/重装不丢，也不入 git）
USER_DATA_DIR = os.path.join(folder_paths.base_path, "user", "0DAYE")
# 历史持久化文件：{history_key: [最新在前]}，仅新增条目/清空时写盘
_HISTORY_FILE = os.path.join(USER_DATA_DIR, "text_cache_history.json")


def _load_history():
    """启动时从磁盘恢复历史；文件缺失/损坏一律按空历史兜底（不影响节点运行）。"""
    try:
        with open(_HISTORY_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return {}
    out = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                key = int(k)
            except (TypeError, ValueError):
                continue
            texts = v.get("texts") if isinstance(v, dict) else v
            if isinstance(texts, list):
                texts = [t for t in texts if isinstance(t, str) and t][:HISTORY_MAX]
                if texts:
                    out[key] = {"texts": texts}
                    # 回写标记：[裸主体, 拼好后的文本]；texts[0] 必须仍是那一条才有效
                    wb = v.get("wb") if isinstance(v, dict) else None
                    if (isinstance(wb, list) and len(wb) == 2
                            and all(isinstance(x, str) and x for x in wb)
                            and texts[0] == wb[1]):
                        out[key]["wb"] = wb
    return out


# 模块级历史缓存：key -> {"texts": [...]}；启动时从 _HISTORY_FILE 恢复，写操作落盘持久化
_HISTORY = _load_history()


def _save_history():
    """原子写盘（先 tmp 后替换，防写一半损坏）；只存非空抽屉。写失败仅告警，不影响执行。
    有回写标记的抽屉存 {"texts": [...], "wb": [裸主体, 拼好文本]}，其余存纯列表（兼容旧文件）。"""
    data = {}
    for k, v in _HISTORY.items():
        texts = v.get("texts")
        if not texts:
            continue
        wb = v.get("wb")
        if isinstance(wb, list) and len(wb) == 2:
            data[str(k)] = {"texts": texts, "wb": wb}
        else:
            data[str(k)] = texts
    try:
        os.makedirs(USER_DATA_DIR, exist_ok=True)
        tmp = _HISTORY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _HISTORY_FILE)
    except Exception as e:
        print(f"[TextCache] 警告：历史写盘失败：{e}")


def history_preview(key):
    """只读查询：某抽屉历史清单（_preview 同款行格式），供前端面板在重启/加载工作流后恢复显示。
    无抽屉或空历史返回 ""（前端显示「暂无历史」）。"""
    try:
        key = int(key)
    except (TypeError, ValueError):
        key = 0
    if key < 0:
        key = 0
    texts = _HISTORY.get(key, {}).get("texts") or []
    return _preview(texts) if texts else ""


def clear_history(key):
    """清空指定抽屉的历史（内存+磁盘同步）。返回是否有内容被清。供 __init__ 的 API 路由调用。"""
    try:
        key = int(key)
    except (TypeError, ValueError):
        key = 0
    if key < 0:
        key = 0  # 与 _history_bucket 同一兜底
    existed = bool(_HISTORY.get(key, {}).get("texts"))
    _HISTORY.pop(key, None)
    _save_history()
    return existed


def _history_bucket_obj(key):
    """抽屉对象（含 texts 与可选 wb 回写标记）；key 兜底规则同下。"""
    if key is None or key < 0:
        key = 0  # 兜底：前端正常会把 -1 替换成节点实例 id；API 直调时归 0 号抽屉
    return _HISTORY.setdefault(key, {"texts": []})


def _history_bucket(key):
    return _history_bucket_obj(key)["texts"]


def latest_history_text(history_key):
    """只读查询：某抽屉历史最新一条（无则 ""）。供同插件 SaveImageMetadata 静态追溯回退用——
    文本缓存在采样链上游、必先于保存节点执行（拓扑序），同一遍运行内读到的就是本轮实际输出文本；
    上游被静音时读到的是上一轮的冻结文本。只读，不创建空抽屉。"""
    try:
        key = int(history_key)
    except (TypeError, ValueError):
        key = 0
    if key < 0:
        key = 0
    texts = _HISTORY.get(key, {}).get("texts") or []
    return texts[0] if texts else ""


def _record(texts, text):
    if text and (not texts or texts[0] != text):
        texts.insert(0, text)
        del texts[HISTORY_MAX:]
        return True
    return False


def _promote(texts, text):
    """把「本次实际用过的文本」提到首条（用过即置顶）。
    - 已在首条：不动，返回 False（重复运行不写盘）
    - 在抽屉其它位置：删掉那一条再插到 0，总数不变（回填旧条目不再产生重复）
    - 抽屉里没有：插到 0 当新条目，沿用 50 条上限截断
    """
    if not text or (texts and texts[0] == text):
        return False
    if text in texts:
        texts.remove(text)  # 只删第一个匹配
        texts.insert(0, text)
        return True
    texts.insert(0, text)
    del texts[HISTORY_MAX:]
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


class TextCacheWithHistory(io.ComfyNode):
    """文本缓存与历史回溯 v4：自动判定（覆盖→直通→历史）+ 触发词前缀拼接，按 key 隔离，50 条历史。"""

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
                    max=HISTORY_MAX - 1,
                    advanced=True,
                    tooltip="历史模式下输出第几条历史：0=最近一条，1=前一条……（最多保留 50 条）",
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
                "按 history_key 隔离，每抽屉最近 50 条去重；历史持久化到插件目录 JSON，重启保留。"
            ),
        )

    @classmethod
    def execute(cls, mode, text=None, trigger_text=None, override_text="",
                prefix_switch=False, prefix="", history_key=-1, history_index=0):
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

        bucket = _history_bucket_obj(history_key)
        texts = bucket["texts"]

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
            changed = _promote(texts, out_text)  # 用过即置顶：含回放旧条目，不产生重复
        elif record:
            # 回填旧条目（override_text 命中已有文本）改为提升而非插重复；新文本才新增
            changed = _promote(texts, out_text) if out_text in texts else _record(texts, out_text)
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
            _save_history()  # 只在真正变更时落盘

        # 关键：必须带 ui 返回，否则后端 len(output_ui)>0 不成立 → 不广播 executed
        # 事件 → 前端历史面板永远收不到刷新数据。ui 的值必须是列表（后端会按可迭代展开）。
        hist_list = _preview(texts)
        ui = {"text": [out_text], "history_list": [hist_list]}
        if used_history:
            # 用过即置顶会让「编号→文本」漂移（index=4 的那条已到 0 号位）。
            # 回传 0 让前端把 history_index 控件同步归零，下一轮仍指向同一条文本。
            # 上游/自动②/回填路径不参与置顶，不带该键（前端因此不改控件）。
            ui["history_index"] = [0]
        return io.NodeOutput(out_text, hist_list, ui=ui)
