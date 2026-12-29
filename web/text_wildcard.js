// 多功能文本通配符（TextWildcardProcessor）前端面板 —— comfy_0DAYE
// 节点体内是一块 DOM 面板：状态行（词库/行数/组合数/本批/游标/LoRA）+ 8 个操作按钮，
// 高度可由底部手柄单独拖动，持久化在 node.properties.odWcH（随工作流保存）。
//
// 关键机制（与 history_panel.js 同源，勿改坏）：
//   LiteGraph：_arrangeWidgets/distributeSpace 在「有 computeLayoutSize 的 widget」间均分富余高度
//     → 面板钉死 computeLayoutSize min=max=p.h（不参与分配）；
//   Nodes 2.0：widget 由 CSS Grid 渲染，行高只有 auto（hasLayoutSize=true，参与均分）与
//     min-content（固定为内容高）两种 → 必须让 computeLayoutSize 呈现为 null
//     （hasLayoutSize=false → min-content 行）+ root 元素写死 flex:none + 像素高。
//   引擎设置切换【不刷新页面】（bundle 实测无 onChange/reload）→ 所有引擎判定必须现查
//   isVueNodes()、禁止按挂载时锁存。
//
// 批量排队（派发模式）：
//   前端直接 POST /prompt，逐条发送、每条带 client-minted prompt_id 与
//   extra_data.0daye_batch={id,node,index,total,ts}，并把 inputs.dispatch_index 改成该条序号
//   （后端在派发模式期间冻结轮转游标，保证整批清单稳定）。
//   停止/出错时按 batch.id 精确清理剩余任务 —— 只删本批，绝不 wipe_queue。
import { app } from "../../../scripts/app.js";
import { isVueNodes, collapseFit, installCollapseFit, onEngineSwitch, installPanelResync } from "./od_engine.js";
import {
  decideStateKey, buildStatusLines, keyConflictText, batchMetaText, missingRootsText,
  planSeeds, batchOneText, CTRL_WIDGET,
  PAGES, PAGE_WIDGETS, currentPageId, pageOfWidget, pageHeightKey, pageTargetH,
  mergeOptions, PICK_MODES, DEFAULT_PICK_MODE, normalizeComboValue, guardText, maxTasksIdleText,
  batchProgressText, batchButtonState, pauseConfirmText, resumeConfirmText, abandonConfirmText,
  appendWildcardRef, buildLevelOptions, pickModeHint, appendCustomLora,
  decideLoraPick, loraPickHint, HIDDEN_WIDGETS, navTarget, parentDir,
  loraDirsFromNames, reuseList, NAV_UP, NAV_DIR_PREFIX,
  canonicalLoraPath, loraNameOptions, loraDirOptions, loraCurrentLine, loraEnabledLine,
} from "./text_wildcard_core.js";

const NODE_NAME = "TextWildcardProcessor";
const PANEL_H = 204; // 默认面板高度（px）：取值方式说明一行 + 输出预览 + 两行按钮
const PANEL_MIN = 132; // 面板最小高度（状态区可压扁，底部两行按钮 + 标签栏不被裁）
const PANEL_MAX = 600; // 面板最大高度
const COUNT_DEBOUNCE = 500; // 统计请求去抖（ms）
// 大词库目录（上千文件）build_index 首次扫描 + 组合数计算要 1 秒以上，冷启动更久；
// 600ms 会频繁超时 → 统计失败把「本批」卡在旧值。放宽到 12 秒，配合超时下限显示。
const COUNT_TIMEOUT = 12000; // 统计请求超时（ms）→ 按 >1e6 下限显示
const BATCH_PROP = "odWcBatch"; // node.properties 里记录本批 {id,total,sent,ts,paused}
const PAUSE_POLL_MS = 1500; // 暂停等待当前任务时的轮询间隔
const TEMPLATE_MIN_H = 150; // 「提示词模板」手动输入框的基础最小高度（px）
const TEMPLATE_CUT_LINES = 2; // 在基础高度上再矮几行（按前端 textarea 行高精确换算，不裁首行）
const TEMPLATE_MAX_H = 420; // 拖高节点时文本区最多长到多高（px）
const WHOLE_DIR = "（整个目录）"; // 目录引用叶子后缀：树形下拉里「目录」靠它变成可点选的叶子

const STYLE_ID = "0daye-wcpanel-style";

function ensureStyle() {
  if (document.getElementById(STYLE_ID)) return;
  const el = document.createElement("style");
  el.id = STYLE_ID;
  el.textContent = `
    /* Vue(Nodes 2.0)：DOM widget 包装 div.dom-widget 默认落 subgrid 第一子列(min-content)，
    宽度只由内容决定、节点拉宽时不跟随。:has() 声明式跨满两列，重建包装 div 自动重新匹配。 */
div.dom-widget:has(> .od-wc){grid-column:1 / -1;min-width:0;}
/* LoRA 页只读行同理：跨满两列，否则 Vue 下挤在 min-content 首列里 */
div.dom-widget:has(> .od-wc-loracur){grid-column:1 / -1;min-width:0;}
.od-wc{width:100%;height:100%;box-sizing:border-box;display:flex;flex-direction:column;
      background:#16161b;color:#cfcfd6;font-family:Consolas,'Microsoft YaHei',monospace;
      font-size:12px;line-height:1.55;padding:4px 6px;border-top:1px solid #33333c;}
    .od-wc-status{flex:1 1 auto;min-height:0;overflow-y:auto;white-space:pre-wrap;
      word-break:break-word;color:#c8ccd4;}
    .od-wc-line-warn{color:#d8a657;}
    /* 输出预览区 */
    .od-wc-preview{flex:none;margin-bottom:3px;border:1px solid #33333c;border-radius:3px;padding:3px 6px;}
    .od-wc-preview-label{color:#8a8a96;font-size:10px;margin-bottom:2px;}
    .od-wc-preview-body{color:#cfe8c0;font-size:12px;white-space:pre-wrap;word-break:break-word;
      max-height:84px;overflow-y:auto;}
    /* 取值方式说明：一行常驻，切换取值方式立即更新 */
    .od-wc-modehint{flex:none;margin-bottom:3px;color:#9fb0c8;font-size:11px;
      white-space:normal;word-break:break-word;}
    /* LoRA 页「当前：…」只读行：紧跟 lora_pick 下方，单行不换行、过长省略 */
    .od-wc-loracur{width:100%;box-sizing:border-box;padding:0 8px;color:#9fb0c8;font-size:11px;
      line-height:19px;height:19px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
      font-family:Consolas,'Microsoft YaHei',monospace;}
    .od-wc-loracur.od-wc-loracur-warn{color:#d8a657;}
    .od-wc-btns{flex:none;display:grid;grid-template-columns:repeat(4,1fr);gap:4px;margin-top:4px;}
    /* 第二行（暂停 / 继续 / 放弃）：3 等分，与上面一行视觉上留一点间距 */
    .od-wc-btns2{grid-template-columns:repeat(3,1fr);margin-top:3px;}
    .od-wc-btn{flex:none;border:1px solid #4a4a55;background:#26262d;color:#cfcfd6;
      border-radius:3px;padding:2px 4px;font-size:11px;cursor:pointer;white-space:nowrap;
      overflow:hidden;text-overflow:ellipsis;}
    .od-wc-btn:hover{border-color:#7a7a88;background:#33333c;}
    .od-wc-btn.od-wc-danger:hover{border-color:#a06060;background:#3a2a2c;color:#f0d0d0;}
    .od-wc-btn:disabled{opacity:.45;cursor:default;}
    .od-wc-grip{flex:none;height:8px;cursor:ns-resize;margin:2px -6px -4px;
      background:linear-gradient(to bottom,transparent 2px,#3a3a44 2px,#3a3a44 3px,transparent 3px,
        transparent 5px,#3a3a44 5px,#3a3a44 6px,transparent 6px);}
    .od-wc-grip:hover{background-color:#2a2a31;}
    /* 标签栏：固定 28px、margin:0（旧引擎元素高 = 行高 - margin*2），三页等分 */
    .od-wc-tabs{display:flex;align-items:stretch;gap:4px;height:28px;margin:0;padding:2px 0;
      box-sizing:border-box;width:100%;}
    .od-wc-tabs button{flex:1 1 0;min-width:0;border:1px solid #3a3a44;background:#1c1c22;
      color:#a9a9b4;border-radius:3px;font-size:11px;font-family:inherit;cursor:pointer;
      padding:0 4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
    .od-wc-tabs button:hover{border-color:#6a6a78;color:#dedee6;}
    .od-wc-tabs button.on{border-color:#8a6;background:#26301f;color:#cfe8c0;}
  `;
  document.head.appendChild(el);
}

// —— 面板高度状态：p.h（节点单位），持久化到 node.properties.odWcH ——
function clampPanelH(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return PANEL_H;
  return Math.max(PANEL_MIN, Math.min(PANEL_MAX, n));
}
function readStoredPanelH(node) {
  return clampPanelH(node?.properties?.odWcH);
}
function persistPanelH(node, h) {
  try {
    node.properties = node.properties || {};
    node.properties.odWcH = h;
  } catch (_) {}
}

// Vue 模式写死像素高（+flex:none 压过包装层 flex:1）；旧版交给布局层分配
function applyPanelRootH(p) {
  if (isVueNodes()) {
    p.root.style.flex = "none";
    p.root.style.height = `${p.h}px`;
  } else {
    p.root.style.flex = "";
    p.root.style.height = "100%";
  }
}

// 前端公式 = (widget.width ?? node.width) - margin*2，残留 width 会压过 node.width
function lockWidgetWidth(w) {
  if (!w || w._odWidthLocked) return;
  try {
    Object.defineProperty(w, "width", {
      configurable: true,
      get() {
        const nw = Math.round(Number(this.node?.size?.[0])) || 0;
        return nw;
      },
      set() {},
    });
    w._odWidthLocked = true;
  } catch (_) {}
}

function pinRootW(node, p) {
  if (!p?.root || !node) return;
  const nw = Math.round(Number(node.size?.[0])) || 0;
  if (nw < 80) return;
  const want = `${nw - 20}px`;
  if (p.root.style.width !== want) p.root.style.width = want;
}

function widgetOf(node, name) {
  return node.widgets?.find((w) => w.name === name);
}
function wv(node, name, dflt) {
  const w = widgetOf(node, name);
  if (!w || w.value === undefined || w.value === null) return dflt;
  return w.value;
}
// 取某个 combo 当前的选项集合（用于「写入值必须是选项里的那一条」的归一）
function widgetOptions(node, name) {
  const w = widgetOf(node, name);
  const o = w?.options?.values;
  return Array.isArray(o) ? o.filter((x) => typeof x === "string") : [];
}
// 取值方式统一读取：两种引擎、数字下标、全角括号都归一到 PICK_MODES 里的那一项
function pickModeOf(node) {
  return normalizeComboValue(wv(node, "pick_mode", DEFAULT_PICK_MODE), PICK_MODES, DEFAULT_PICK_MODE);
}

// 统一可见反馈：状态行常驻 + 控制台留痕（按钮 1.2 秒的闪字容易被错过，只作辅助）
function notify(node, text) {
  const st = node?._odWc;
  const msg = String(text || "");
  try { console.debug(`[0daye/wc] ${msg}`); } catch (_) {}
  if (!st) return msg;
  st.last = msg;
  try { renderStatus(node); } catch (_) {}
  return msg;
}
// 瞬时提示：优先用前端 toast（非第一页时状态面板是隐藏的，提示看不见）；
// 老引擎没有 extensionManager 时退回状态行 + 控制台。
function toastMsg(node, text, severity = "info") {
  const msg = String(text || "");
  try {
    const t = app.extensionManager?.toast;
    if (t?.add) {
      t.add({ severity, summary: "多功能文本通配符", detail: msg, life: 3200 });
      return msg;
    }
  } catch (_) {}
  return notify(node, msg);
}
function setWidgetOptions(node, name, options) {
  const w = widgetOf(node, name);
  if (!w) return;
  const merged = mergeOptions(options, w.value);
  if (!merged.values.length) return;
  try {
    w.options = w.options || {};
    w.options.values = merged.values;
    w.value = merged.value;
  } catch (_) {}
  // 换选项会触发 Nodes 2.0 重算可见性（默认 shown）→ 把「当前页不该显示」的状态钉回去
  if (node?._odWcTabHidden?.has(w)) setWidgetTabHidden(node, w, true);
}

// —— state_key=-1（自动）时写入当前节点实例编号 ——
// —— state_key 分配 ——
// properties.odWcStateKey 记录「这个 state_key 当初是为哪个节点实例写的」：
// 复制/粘贴（或粘进别的工作流）会换 node.id 但保留控件值，若不跟着改，两个节点就共用
// 一份游标 —— 顺序/逐行推进互相踩，表现为「跳行/重复」。判定逻辑在 core 里（可离线单测）。
const KEY_PROP = "odWcStateKey";
function autoAssignKey(node) {
  const kw = widgetOf(node, "state_key");
  if (!kw) return;
  node.properties = node.properties || {};
  const res = decideStateKey({
    cur: kw.value,
    owner: node.properties[KEY_PROP],
    nodeId: node.id,
  });
  if (res.changed) kw.value = res.value;
  if (res.owner != null) node.properties[KEY_PROP] = res.owner;
}

function uuid() {
  try {
    if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  } catch (_) {}
  return "0daye-" + Date.now().toString(16) + "-" + Math.random().toString(16).slice(2, 10);
}
function clientId() {
  try {
    return app.api?.clientId || app.api?.client_id || "0daye";
  } catch (_) {
    return "0daye";
  }
}

// —— 状态文本（拼装逻辑在 core，便于离线单测）——
function renderStatus(node) {
  const st = node._odWc;
  if (!st) return;
  const s = st.stat || {};
  // 状态行只跟随模板：有 __引用__ 显示「引用：__x__」+ 该引用行数；模板为空/没引用分别提示
  const tpl = String(wv(node, "template", "") || "");
  const hasTpl = !!tpl.trim();
  const refKey = s.refKey || "";
  const showRef = !!(hasTpl && refKey);
  const shownLines = showRef && typeof s.refLines === "number" ? s.refLines : s.lines;
  const { lines, warn } = buildStatusLines({
    ref: showRef ? refKey : "",
    tplEmpty: !hasTpl,
    lines: shownLines,
    files: s.files,
    combo: s.combo,
    batch: s.batch,
    cursor: st.cursor,
    loraMode: wv(node, "lora_mode", "不使用"),
    loraText: s.lora,
    // 第一页只给一句「已启用（模式）」，完整细节在 LoRA 页的只读行里
    loraEnabled: loraEnabledLine({
      loraMode: wv(node, "lora_mode", "不使用"),
      loraCustom: wv(node, "lora_custom", ""),
    }),
    last: st.last,
    warn: s.warn,
    notice: s.notice,
    decWarn: s.decWarn,
    oneBatch: batchOneText({ pickMode: pickModeOf(node),
                            batch: s.batch, lines: shownLines,
                            hasRef: showRef,
                            maxTasks: wv(node, "max_tasks", 20) }),
    maxTasksIdle: maxTasksIdleText({ pickMode: pickModeOf(node),
                                    maxTasks: wv(node, "max_tasks", 20) }),
    keyConflict: keyConflictText(app.graph?._nodes || app.graph?.nodes || [], node.id,
                                 wv(node, "state_key", node.id)),
    missingRoots: missingRootsText(st.missingRoots),
    batchMeta: batchMetaText(pickModeOf(node),
                             !!wv(node, "dispatch_mode", false), s.batch),
    batchProgress: batchStateOf(node).paused
      ? batchProgressText({
          total: batchStateOf(node).total, done: batchStateOf(node).done,
          pending: batchStateOf(node).pendingCount, paused: true,
          pausedAt: batchStateOf(node).pausedAt,
        })
      : "",
  });
  st.statusEl.textContent = lines.join("\n");
  st.statusEl.className = "od-wc-status" + (warn ? " od-wc-line-warn" : "");
  if (st.modeHint) {
    st.modeHint.textContent = pickModeHint(pickModeOf(node), {
      lineIndex: wv(node, "line_index", 1),
    });
  }
  renderLoraCur(node);
}

// —— 统计（去抖 + 过期丢弃 + 超时下限）——
function scheduleCount(node, delay = COUNT_DEBOUNCE) {
  const st = node._odWc;
  if (!st) return;
  clearTimeout(st.countTimer);
  st.countTimer = setTimeout(() => { requestCount(node); }, delay);
}

async function requestCount(node, timeoutMs = COUNT_TIMEOUT) {
  const st = node._odWc;
  if (!st) return;
  const mySeq = ++st.countSeq;
  const body = {
    template: wv(node, "template", ""),
    max_depth: wv(node, "max_depth", 64),
    pick_mode: pickModeOf(node),
    batch_source: wv(node, "batch_source", "按行"),
    max_tasks: wv(node, "max_tasks", 20),
    state_key: Number(wv(node, "state_key", node.id)) || 0,
  };
  const ac = typeof AbortController === "function" ? new AbortController() : null;
  const to = setTimeout(() => { try { ac?.abort(); } catch (_) {} }, Math.max(200, Number(timeoutMs) || COUNT_TIMEOUT));
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/wildcard/count", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: ac?.signal,
    });
    clearTimeout(to);
    if (mySeq !== st.countSeq) return; // 过期响应丢弃
    if (!r.ok) throw new Error(String(r.status));
    const d = await r.json();
    if (!d?.ok) throw new Error(d?.error || "count");
    st.stat = {
      combo: d.combo_text,
      lines: d.lines,
      refKey: d.ref_key || "",
      refLines: d.ref_lines,
      files: d.files,
      batch: d.batch,
      warn: d.unknown ? "词库含循环引用，组合数无法精确统计" : "",
      notice: d.notice || "",
    };
    // 游标：排队时固化它，保证整批清单不随别处的推进而漂移
    if (typeof d.cursor === "number") st.cursor = d.cursor;
    const dec = d.decode || {};
    const badDec = (Number(dec.gbk) || 0) + (Number(dec.latin1) || 0);
    if (badDec > 0) {
      const nm = Array.isArray(dec.names) && dec.names.length ? `（${dec.names.join("、")}）` : "";
      st.stat.decWarn = `${badDec} 个词库按 GBK/latin-1 解码${nm}，如显示乱码请另存为 UTF-8`;
    }
    resolvePreview(node);
  } catch (e) {
    clearTimeout(to);
    if (mySeq !== st.countSeq) return;
    st.stat = Object.assign({}, st.stat, {
      combo: ">1e6",
      batch: st.stat?.batch ?? 1,
      warn: "统计超时，组合数按 >1e6 显示（可点「重新统计」重试）",
    });
  }
  renderStatus(node);
}

// 写控件值：LiteGraph 直接改 value；Nodes 2.0 的文本框/DOM 控件还要同步内部元素再重绘
function setWidgetValue(node, name, value) {
  const w = widgetOf(node, name);
  if (!w) return false;
  w.value = value;
  try {
    if (w.inputEl && w.inputEl.value !== value) w.inputEl.value = value;
  } catch (_) {}
  try {
    node.setDirtyCanvas?.(true, true);
    app.graph?.setDirtyCanvas?.(true, true);
  } catch (_) {}
  return true;
}

// —— 全量清单共享缓存（方案 D）——
// 之前每个节点创建/加载各拉一遍 /dirs、/tree、/lora_names（每节点 ≈800KB），且每次重建
// 都是新数组。现在：模块级共享 + 30 秒 TTL + 同签名复用同一数组对象，未过期不重复请求。
const LIST_TTL = 30000;      // 全量清单缓存时长（点「刷新词库」强制失效）
const LIST_DEBOUNCE = 150;   // 新建/加载/按钮三处触发合并窗口
const LISTS = {
  tree: { at: 0, sig: "", dirs: [], files: [], dirSig: "", fileSig: "" },
  lora: { at: 0, sig: "", names: [], dirs: [], nameSig: "" },
  dirs: { at: 0, data: null },
};
const INFLIGHT = { tree: null, lora: null, dirs: null };

function listFresh(bucket) {
  return !!bucket && bucket.at > 0 && Date.now() - bucket.at < LIST_TTL;
}

async function sharedFetch(kind, url, apply) {
  if (INFLIGHT[kind]) return INFLIGHT[kind];
  const p = (async () => {
    const r = await app.api.fetchApi(url);
    if (!r.ok) throw new Error(String(r.status));
    return apply(await r.json());
  })();
  INFLIGHT[kind] = p;
  try {
    return await p;
  } finally {
    if (INFLIGHT[kind] === p) INFLIGHT[kind] = null;
  }
}

// /wildcard/dirs（词库根概要 + LoRA 目录 + 缺失根）
async function fetchDirsShared(force) {
  if (!force && listFresh(LISTS.dirs)) return LISTS.dirs.data;
  return sharedFetch("dirs", `/comfy_0DAYE/wildcard/dirs?refresh=${force ? 1 : 0}`, (d) => {
    LISTS.dirs = { at: Date.now(), data: d };
    return d;
  });
}

// /wildcard/tree（全量目录 + 全量词库文件；签名一致则复用同一数组）
async function fetchTreeShared(force) {
  if (!force && listFresh(LISTS.tree)) return LISTS.tree;
  return sharedFetch("tree", "/comfy_0DAYE/wildcard/tree", (d) => {
    const prev = LISTS.tree;
    const dirs = reuseList({ prev: prev.dirs, prevSig: prev.dirSig,
                             next: Array.isArray(d?.dirs) ? d.dirs : [] });
    const files = reuseList({ prev: prev.files, prevSig: prev.fileSig,
                              next: Array.isArray(d?.files) ? d.files : [] });
    LISTS.tree = {
      at: Date.now(),
      sig: `${dirs.sig}|${files.sig}`,
      dirs: dirs.values, files: files.values,
      dirSig: dirs.sig, fileSig: files.sig,
    };
    return LISTS.tree;
  });
}

// /wildcard/lora_names（全量 LoRA 清单；目录由清单反推，下钻只换 cwd 不再请求）
async function fetchLoraShared(force) {
  if (!force && listFresh(LISTS.lora)) return LISTS.lora;
  return sharedFetch("lora", "/comfy_0DAYE/wildcard/lora_names?dir=", (d) => {
    const prev = LISTS.lora;
    const names = reuseList({ prev: prev.names, prevSig: prev.nameSig,
                              next: Array.isArray(d?.names) ? d.names.filter((x) => x) : [] });
    LISTS.lora = {
      at: Date.now(),
      sig: names.sig,                    // 目录由名称反推，签名只需覆盖名称
      names: names.values,
      dirs: names.reused ? prev.dirs : loraDirsFromNames(names.values),
      nameSig: names.sig,
    };
    return LISTS.lora;
  });
}

// 当前层选项（同数据签名 + 同 cwd → 复用同一个数组对象，不触发前端重渲染）
function levelOptions(node, which) {
  const st = node._odWc;
  const cwd = st?.cwd?.[which] || "";
  const src = which === "add" ? LISTS.tree : LISTS.lora;
  const key = `${which}|${src.sig}|${cwd}`;
  const cache = st?.levelCache || {};
  if (cache[which]?.key === key) return cache[which].values;
  const values = buildLevelOptions({
    cwd,
    dirs: which === "add" ? LISTS.tree.dirs : LISTS.lora.dirs,
    files: which === "add" ? LISTS.tree.files : LISTS.lora.names,
    wholeDir: WHOLE_DIR,
  });
  if (st) {
    st.levelCache = cache;
    cache[which] = { key, values };
  }
  return values;
}

// 把缓存里的清单铺到本节点控件上：只有签名/层级变化时才赋值（未变直接跳过）
function applyListOptions(node) {
  const st = node._odWc;
  if (!st) return;
  st.cwd = st.cwd || { add: "", lora: "" };
  st.optSig = st.optSig || {};
  const add = levelOptions(node, "add");
  st.addWildcardOptions = add;
  if (st.optSig.add !== (st.levelCache.add?.key || "")) {
    setWidgetOptions(node, "add_wildcard", add);
    st.optSig.add = st.levelCache.add?.key || "";
  }
  const lora = levelOptions(node, "lora");
  st.loraPickOptions = lora;
  if (st.optSig.lora !== (st.levelCache.lora?.key || "")) {
    setWidgetOptions(node, "lora_pick", lora);
    st.optSig.lora = st.levelCache.lora?.key || "";
  }
  // 隐藏内部值仍是「全量 ∪ 当前值」：值域不能收窄，否则前端判「不可用」直接拦住执行
  const names = loraNameOptions({ names: LISTS.lora.names, current: wv(node, "lora_name", "") });
  if (st.optSig.name !== `${LISTS.lora.nameSig}`) {
    setWidgetOptions(node, "lora_name", names);
    st.optSig.name = `${LISTS.lora.nameSig}`;
  } else {
    // 当前值可能刚被改（全量清单没变）：只在值掉出选项时补一次
    const w = widgetOf(node, "lora_name");
    const cur = wv(node, "lora_name", "");
    if (w?.options && cur && !(w.options.values || []).includes(cur)) {
      setWidgetOptions(node, "lora_name", names);
    }
  }
  renderLoraCur(node);
}

// 下钻：切层 → 重建本层选项 → 下拉复位为空占位
function gotoLevel(node, which, dir) {
  const st = node._odWc;
  if (!st) return "";
  st.cwd = st.cwd || { add: "", lora: "" };
  st.cwd[which] = String(dir == null ? "" : dir);
  const ctl = which === "add" ? "add_wildcard" : "lora_pick";
  setWidgetValue(node, ctl, "");
  const w = widgetOf(node, ctl);
  if (w?.options) {
    const opts = which === "add" ? st.addWildcardOptions : st.loraPickOptions;
    w.options.values = (Array.isArray(opts) ? opts : [""]).slice();
  }
  applyListOptions(node);
  return st.cwd[which];
}

// —— 词库清单刷新（刷新词库按钮 / 节点创建 / 加载 / 引擎恢复）——
async function refreshDirs(node, force, silent) {
  const st = node._odWc;
  if (!st) return;
  try {
    if (force) {
      LISTS.tree.at = 0; LISTS.lora.at = 0; LISTS.dirs.at = 0;
    }
    const d = await fetchDirsShared(force);
    if (Array.isArray(d?.dirs) && d.dirs.length) st.stat.files = d.file_count;
    if (Array.isArray(d?.lora_dirs)) {
      // 当前值若已被删掉/改名（或来自树形下拉的 / 写法），补进选项里保持选中，不回落到（全部）
      setWidgetOptions(node, "lora_dir",
        loraDirOptions({ dirs: d.lora_dirs, current: wv(node, "lora_dir", "（全部）") }));
    }
    // 配置了但当前不存在的词库根（路径写错 / 目录被删 / 移动硬盘没插）
    st.missingRoots = Array.isArray(d?.missing) ? d.missing : [];
    await Promise.all([fetchTreeShared(force), fetchLoraShared(force)]);
    applyListOptions(node);
    if (!silent) st.last = force ? "已刷新词库清单" : "";
    scheduleCount(node, 0);
  } catch (e) {
    if (!silent) {
      st.last = `刷新词库失败（${e?.message || e}）：后端路由不可用或请求超时——请确认后端已加载本插件后重试`;
    }
    try { console.debug("[0daye/wc] refreshDirs 失败", e); } catch (_) {}
    renderStatus(node);
  }
}

// 新建/加载期合并触发：150ms 内多次调用只发一轮（并走共享缓存）
function scheduleRefresh(node) {
  const st = node?._odWc;
  if (!st) return;
  clearTimeout(st.refreshTimer);
  st.refreshTimer = setTimeout(() => {
    st.refreshTimer = 0;
    refreshDirs(node, false, true);
  }, LIST_DEBOUNCE);
}

// —— 添加通配符：把选中项（文件或目录）追加成 __路径__ + ", "，累加不覆盖 ——
function insertWildcard(node, path) {
  const p = String(path || "").trim();
  if (!p) return;
  setWidgetValue(node, "template", appendWildcardRef(wv(node, "template", ""), p));
  scheduleCount(node, 0);
  renderStatus(node);
}

// —— 输出预览：只读解析（dry_run，不推进游标），显示第 1 条 + 总条数 ——
async function resolvePreview(node) {
  const st = node._odWc;
  if (!st) return;
  const mySeq = st.countSeq;
  const body = {
    template: wv(node, "template", ""),
    pick_mode: pickModeOf(node),
    seed: Number(wv(node, "seed", 0)) || 0,
    max_tasks: wv(node, "max_tasks", 20),
    batch_source: wv(node, "batch_source", "按行"),
    line_index: wv(node, "line_index", 1),
    state_key: Number(wv(node, "state_key", node.id)) || 0,
    max_depth: wv(node, "max_depth", 64),
    sequence_scope: wv(node, "sequence_scope", "仅词库行"),
  };
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/wildcard/resolve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (mySeq !== st.countSeq) return;
    if (!r.ok) throw new Error(String(r.status));
    const d = await r.json();
    if (!d?.ok) throw new Error(d?.error || "resolve");
    const list = Array.isArray(d.text_list) ? d.text_list : [];
    const el = st.previewBody;
    if (!el) return;
    if (list.length > 1) {
      el.textContent = `${d.text || ""}\n（本批共 ${list.length} 条，仅显示第 1 条）`;
    } else {
      el.textContent = d.text || "（模板为空 / 未命中词库：用上面的「添加通配符」选一个词库）";
    }
  } catch (_) {
    // 预览失败静默，不影响状态行
  }
}

// 下拉点选：先判断是不是「下钻导航」，再按当前 LoRA 模式决定写 lora_custom / lora_name / lora_dir
function pickLora(node) {
  const st = node._odWc;
  const v = wv(node, "lora_pick", "");
  if (!v) return;
  const nav = navTarget(v, { upText: NAV_UP, dirPrefix: NAV_DIR_PREFIX });
  if (nav) {
    const dir = nav.up ? parentDir(st?.cwd?.lora || "") : nav.dir;
    gotoLevel(node, "lora", dir);
    const msg = nav.up ? `已返回上级：${dir || "（根）"}` : `已进入目录：${dir}`;
    if (st) st.last = msg;
    toastMsg(node, `${msg}（点「${NAV_UP}」可回上层）`, "info");
    renderStatus(node);
    return;
  }
  const act = decideLoraPick({ loraMode: wv(node, "lora_mode", "不使用"), value: v, wholeDir: WHOLE_DIR });
  const reset = () => {
    setWidgetValue(node, "lora_pick", "");
    const w = widgetOf(node, "lora_pick");
    // 选项重铺成新数组：双引擎下拉都靠它回到空占位，才能连续点选
    if (w?.options) {
      const opts = node._odWc?.loraPickOptions;
      w.options.values = (Array.isArray(opts) ? opts : [""]).slice();
    }
  };
  if (act.kind === "append") {
    const res = appendCustomLora(wv(node, "lora_custom", ""), act.file);
    if (res.added) {
      setWidgetValue(node, "lora_custom", res.text);
      if (st) {
        st.last = `已添加到自定义列表：${res.name}`;
        st.lastCustom = res.name; // 只读状态行显示「已加入 xxx（共 N 项）」
      }
      renderStatus(node);
    } else if (res.reason === "dup") {
      const msg = `已在自定义列表里，跳过：${res.name}（想改权重先在文本框里删掉它）`;
      if (st) st.last = msg;
      toastMsg(node, msg, "warn");
      renderStatus(node);
    }
    reset();
    return;
  }
  if (act.kind === "name") {
    // 写回「选项清单里的那一条」：树里是 / 写法、清单可能是 \ 写法，直接写 / 会被前端判成不可用
    const opts = widgetOptions(node, "lora_name");
    const v = canonicalLoraPath(act.file, opts);
    setWidgetValue(node, "lora_name", v);
    if (!opts.includes(v)) setWidgetOptions(node, "lora_name", opts.concat([v]));
    if (st) st.last = `已写入 LoRA 名称：${v}`;
    toastMsg(node, `LoRA 名称 = ${v}`, "info");
    renderStatus(node);
    reset();
    return;
  }
  if (act.kind === "dir") {
    const dopts = widgetOptions(node, "lora_dir");
    const v = canonicalLoraPath(act.dir || "（全部）", dopts);
    setWidgetValue(node, "lora_dir", v);
    if (!dopts.includes(v)) setWidgetOptions(node, "lora_dir", dopts.concat([v]));
    if (st) st.last = act.notice || `已写入 LoRA 目录：${v}`;
    if (act.notice) toastMsg(node, act.notice, "info");
    renderStatus(node);
    reset();
    return;
  }
  if (act.kind === "notice" && act.notice) {
    // 只提示、不写值：点目录在固定/自定义列表下没有意义，明确告诉用户下一步该点什么
    if (st) st.last = act.notice;
    toastMsg(node, act.notice, "warn");
    renderStatus(node);
  }
  reset();
}

async function resetRotation(node, btn) {
  const key = Number(wv(node, "state_key", node.id));
  const isAll = !(key >= 0);
  let payload;
  if (isAll) {
    if (!window.confirm("state_key=-1：这会把【所有节点】的轮转游标一起清空（顺序/逐行推进将从头开始）。确定继续吗？")) return;
    payload = { key: -1, what: "all", all: true };   // 后端要求显式 all:true 才允许清全部
  } else {
    if (!window.confirm(`确定重置本节点的轮转游标吗？（state_key=${key}，顺序/逐行推进将从第一行重新开始）`)) return;
    payload = { key, what: "all" };
  }
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/wildcard/state/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d?.ok) throw new Error(d?.error || String(r.status));
    node._odWc.cursor = 0;
    renderStatus(node);
    flash(btn, "已重置");
  } catch (e) {
    node._odWc.last = `重置失败：${e?.message || e}`;
    renderStatus(node);
    flash(btn, "重置失败");
  }
}

function flash(btn, text) {
  if (!btn) return;
  const old = btn.textContent;
  btn.textContent = text;
  btn.disabled = true;
  setTimeout(() => {
    btn.textContent = old;
    btn.disabled = false;
  }, 1200);
}

// 忙碌态：批量排队期间把 8 个按钮全部禁用，避免重复排队/误清队列
function setBusy(node, on) {
  const st = node._odWc;
  if (!st) return;
  st.busy = !!on;
  for (const b of [...Array.from(st.btns?.children || []), ...Array.from(st.btns2?.children || [])]) {
    if (on) {
      if (!b.dataset.odWcLabel) b.dataset.odWcLabel = b.textContent;
      b.disabled = true;
    } else {
      b.disabled = false;
      if (b.dataset.odWcLabel) b.textContent = b.dataset.odWcLabel;
    }
  }
  try { updateBatchUi(node); } catch (_) {}
}

// —— 批量排队：逐条 POST /prompt（派发模式），支持中途精确清理 ——
async function queueBatch(node, btn) {
  const st = node._odWc;
  const rawPick = wv(node, "pick_mode", DEFAULT_PICK_MODE);
  const pick = pickModeOf(node);
  try {
    console.debug("[0daye/wc] queueBatch 点击", {
      rawPick, pick, busy: !!st?.busy, batch: st?.stat?.batch,
    });
  } catch (_) {}
  if (st?.busy) {
    notify(node, guardText({
      current: "正在排队中", expected: "上一批排队结束",
      where: "等上一批排完再点「批量排队」；若长时间无进展，点「停止本批」",
    }));
    return;
  }
  if (batchStateOf(node).paused) {
    const ps = batchStateOf(node);
    notify(node, guardText({
      current: `有暂停中的批次（剩余 ${ps.pendingCount} 条）`,
      expected: "没有暂停中的批次",
      where: "先点「继续本批」把剩余跑完，或点「放弃本批」删掉快照，再排新的",
    }));
    return;
  }
  if (pick !== "全部(批量)") {
    flash(btn, "先改取值方式");
    notify(node, guardText({
      current: pick, expected: "全部(批量)",
      where: "在第一页「词库与取值」里把「取值方式」改成「全部(批量)」后重试",
      extra: rawPick !== pick ? `界面读到的原始值：${String(rawPick)}` : "",
    }));
    return;
  }
  // 条数以「刚统计到的结果」为准：统计失败就不排队，避免静默只排 1 条
  await requestCount(node, 4000);
  const total = Math.max(0, Math.min(1000, Number(st?.stat?.batch) || 0));
  if (!total) {
    flash(btn, "统计失败");
    notify(node, guardText({
      current: "没取到本批条数", expected: "至少 1 条",
      where: "点「重新统计」；确认模板里写了 __词库名__，或把模板留空让节点直接引用所选词库",
      extra: "若一直失败，按 F12 看控制台与后端日志",
    }));
    return;
  }
  if (!window.confirm(`将排队 ${total} 条任务（每条独立执行，可在面板中途停止并清空剩余），继续？`)) return;

  let wf;
  try {
    wf = await app.graphToPrompt();
  } catch (e) {
    try { console.error("[0daye/wc] graphToPrompt 失败", e); } catch (_) {}
    flash(btn, "取工作流失败");
    notify(node, `取当前工作流失败（${e?.message || e}），无法排队——请刷新页面后重试；控制台有详细错误`);
    return;
  }
  const srcPrompt = wf?.output;
  if (!srcPrompt || !srcPrompt[String(node.id)]) {
    flash(btn, "节点未在提示词里");
    notify(node, guardText({
      current: "本节点不在生成的提示词里", expected: "节点参与执行",
      where: "检查这个节点是否被静音/旁路（静音节点不会进入提示词），或先点一次「排队」让工作流重新生成",
    }));
    return;
  }

  const batchId = uuid();
  const sent = [];
  // 固化起始游标：批次执行期间即使游标被别的执行推进，整批清单也不会错位
  const pinCursor = Number.isFinite(Number(st.cursor)) ? Number(st.cursor) : 0;
  // 逐条种子：randomize 时整批各不相同（否则 60 条会全用同一个种子、出图完全一样），
  // 并把用掉的值写回控件，让工作流里的种子看得见（前端原生队列的随机化在这里不生效）
  const seedW = widgetOf(node, "seed");
  const ctrlW = (node.widgets || []).find((w) => w && w.name === CTRL_WIDGET);
  const seedPlan = planSeeds({
    mode: ctrlW?.value, seed: seedW?.value, total,
  });
  let failed = 0;
  setBusy(node, true);
  try {
    for (let i = 0; i < total; i++) {
      const prompt = JSON.parse(JSON.stringify(srcPrompt));
      const inputs = prompt[String(node.id)]?.inputs;
      if (!inputs) { failed = i + 1; break; }
      inputs.dispatch_index = i;
      inputs.dispatch_mode = true;
      inputs.dispatch_cursor = pinCursor;
      if (seedPlan.seeds.length > i) inputs.seed = seedPlan.seeds[i];
      const pid = uuid();
      const body = {
        client_id: clientId(),
        prompt_id: pid,
        prompt,
        extra_data: {
          "0daye_batch": { id: batchId, node: node.id, index: i, total, ts: Date.now() },
        },
        front: i === 0,
      };
      try {
        const r = await app.api.fetchApi("/prompt", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok || d?.error) {
          failed = i + 1;
          st.err = d?.error?.message || d?.error || `HTTP ${r.status}`;
          break;
        }
        sent.push(pid);
      } catch (e) {
        failed = i + 1;
        st.err = String(e?.message || e);
        break;
      }
    }
  } finally {
    setBusy(node, false);
  }

  // 种子写回：randomize/increment 用掉一批后更新控件值（fixed 不动），随工作流保存
  if (seedW && Number.isFinite(Number(seedPlan.next)) && Number(seedW.value) !== Number(seedPlan.next)) {
    setWidgetValue(node, "seed", seedPlan.next);
  }

  node.properties = node.properties || {};
  node.properties[BATCH_PROP] = {
    id: batchId, total, sent, ts: Date.now(), startCursor: pinCursor,
    fingerprint: batchFingerprint(node), paused: null,
  };
  st.batch = node.properties[BATCH_PROP];
  st.last = failed ? `队列出错：${st.err || "未知"}` : `已排队 ${sent.length}/${total} 条（批次 ${batchId.slice(0, 8)}，起 ${pinCursor}）`;
  renderStatus(node);
  try { updateBatchUi(node); } catch (_) {}
  flash(btn, failed ? "部分失败" : `已排队 ${sent.length}`);
}

async function cancelBatch(node, action, btn, which) {
  const st = node._odWc;
  if (st?.busy) {
    notify(node, guardText({
      current: "正在排队中", expected: "上一批排队结束",
      where: "等排队结束再操作；若长时间无进展，先点「停止本批」",
    }));
    return;
  }
  const cur = st?.batch;
  const last = node.properties?.[BATCH_PROP];
  let info;
  if (which === "last") {
    // 「清理上批」只处理更早的批次：同一批次请用「停止本批」
    if (!last?.id) {
      flash(btn, "无上批记录");
      notify(node, guardText({
        current: "还没有任何批次记录", expected: "存在更早的一批",
        where: "先点「批量排队」排一次；如果刚排过，它属于当前批，请用「停止本批」",
      }));
      return;
    }
    if (cur?.id === last.id) {
      flash(btn, "即当前批");
      notify(node, guardText({
        current: "上批就是当前批", expected: "更早的一批",
        where: "改用「停止本批」（清空本批剩余）或「仅停当前」（只中断正在跑的那条）",
      }));
      return;
    }
    info = last;
  } else {
    info = cur || last;
  }
  if (!info?.id) {
    flash(btn, "无批次记录");
    notify(node, guardText({
      current: "没有可停止的批次", expected: "存在正在进行的一批",
      where: "先点「批量排队」；如果队列是在别处排的，用「删同节点项」手动清理",
    }));
    return;
  }
  const label = action === "current" ? "当前任务" : "本批剩余任务";
  if (!window.confirm(`确定停止${label}吗？（只影响批次 ${String(info.id).slice(0, 8)}，其他排队项不动）`)) return;
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/wildcard/batch/cancel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ batch_id: info.id, action, node: node.id }),
    });
    if (!r.ok) throw new Error(String(r.status));
    const d = await r.json();
    st.last = `已清理 ${d.removed ?? 0} 条${d.interrupted ? "，已请求中断当前任务" : ""}`;
    renderStatus(node);
    flash(btn, "已停止");
  } catch (_) {
    flash(btn, "停止失败");
  }
}

// 手动清理「同节点但没有批次标记」的历史排队项（只读列出 → 二次确认 → 显式 id 删除）
async function cleanSiblings(node, btn) {
  const st = node._odWc;
  if (st?.busy) {
    notify(node, guardText({
      current: "正在排队中", expected: "上一批排队结束",
      where: "等排队结束再清理",
    }));
    return;
  }
  try {
    const r = await app.api.fetchApi(`/comfy_0DAYE/wildcard/queue/siblings?node=${encodeURIComponent(node.id)}`);
    if (!r.ok) throw new Error(String(r.status));
    const d = await r.json();
    const items = Array.isArray(d?.items) ? d.items : [];
    if (!items.length) {
      flash(btn, "无排队项");
      notify(node, guardText({
        current: "没有同节点的历史排队项", expected: "存在无批次标记的旧队列项",
        where: "无需清理；想清本批剩余请用「停止本批」",
      }));
      return;
    }
    if (!window.confirm(`发现 ${items.length} 条同节点的历史排队项（无批次标记）。确定全部删除吗？`)) return;
    const r2 = await app.api.fetchApi("/comfy_0DAYE/wildcard/queue/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: items.map((it) => it.id), node: node.id }),
    });
    const d2 = await r2.json().catch(() => ({}));
    flash(btn, `已删 ${d2.removed ?? 0}`);
    if (d2.ignored) {
      st.last = `有 ${d2.ignored} 条不在白名单内已被忽略（只允许删同节点且无批次标记的项）`;
      renderStatus(node);
    }
  } catch (_) {
    flash(btn, "清理失败");
  }
}

// —— 面板构建 ——
function makePanel() {
  ensureStyle();
  const root = document.createElement("div");
  root.className = "od-wc";
  // 输出预览区：显示当前配置解析出的结果（不含 LoRA 标签）
  const preview = document.createElement("div");
  preview.className = "od-wc-preview";
  const previewLabel = document.createElement("div");
  previewLabel.className = "od-wc-preview-label";
  previewLabel.textContent = "输出预览";
  const previewBody = document.createElement("div");
  previewBody.className = "od-wc-preview-body";
  previewBody.textContent = "（改动后点「重新统计」查看解析结果）";
  preview.appendChild(previewLabel);
  preview.appendChild(previewBody);
  // 取值方式说明：把「随机 / 固定 / 顺序 / 全部(批量)」用人话写出来，切换时即时更新
  const modeHint = document.createElement("div");
  modeHint.className = "od-wc-modehint";
  modeHint.textContent = "";
  const status = document.createElement("div");
  status.className = "od-wc-status";
  status.textContent = "（状态加载中…）";
  const btns = document.createElement("div");
  btns.className = "od-wc-btns";
  const grip = document.createElement("div");
  grip.className = "od-wc-grip";
  grip.title = "拖拽调整面板高度";
  root.appendChild(preview);
  root.appendChild(modeHint);
  root.appendChild(status);
  root.appendChild(btns);
  root.appendChild(grip);
  return { root, status, btns, grip, preview, previewBody, modeHint };
}

function makeBtn(label, tip, danger) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "od-wc-btn" + (danger ? " od-wc-danger" : "");
  b.textContent = label;
  b.title = tip || label;
  return b;
}

// —— 面板底部手柄：面板 +delta 的同时节点总高 +delta ——
function attachResizeGrip(node, p) {
  let dragging = false;
  let startY = 0;
  let startH = 0;
  p.grip.addEventListener("pointerdown", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    dragging = true;
    startY = ev.clientY;
    startH = p.h;
    applyPanelRootH(p);
    try { p.grip.setPointerCapture(ev.pointerId); } catch (_) {}
  });
  p.grip.addEventListener("pointermove", (ev) => {
    if (!dragging) return;
    ev.stopPropagation();
    const scale = app.canvas?.ds?.scale || 1;
    const want = Math.round(clampPanelH(startH + (ev.clientY - startY) / scale));
    const delta = want - p.h;
    if (Math.abs(delta) < 0.5) return;
    p.h = want;
    persistPanelH(node, want);
    applyPanelRootH(p);
    node.setSize([node.size[0], node.size[1] + delta]);
    node.setDirtyCanvas?.(true, true);
  });
  const end = () => { dragging = false; };
  p.grip.addEventListener("pointerup", end);
  p.grip.addEventListener("pointercancel", end);
}

// ================================================================ 标签分页
// 机制与 web/image_cache.js 同源（那边已验证，别另发明）：
//   · DOM 标签栏（DOM widget，固定 28px，serialize:false 不占 widgets_values 槽位）；
//   · 非当前页控件只改 `_visibility.surfaces`（canvas/vueNode/panel → never），
//     绝不改 widget.hidden / options.hidden / 从 node.widgets 删除 → 值不丢、序列化完整；
//   · 每页高度记在 properties.odWcTabH[页]（随工作流保存），切页不弹跳；
//   · 拖拽手势期间不 setSize（odWcPointerDown），松手后统一校正一次；
//   · Nodes 2.0 写 options.surfaces / advanced 断言，旧版 canvas 面保持 shown（否则点不动）。
const TAB_H = 28;
const TAB_PROP = "odWcTab";
const TAB_H_PROP = "odWcTabH";
// DOM 控件（不自带取值、不参与分页循环）：标签栏、底部面板、LoRA 页只读行
const TAB_DOM_NAMES = new Set(["0daye_wctabs", "0daye_wcpanel", "0daye_wcloracur"]);
const SETTLE_PX = 4;
let odWcPointerDown = false;

function tabWidgets(node) {
  return (node?.widgets || []).filter(
    (w) => w && typeof w.name === "string" && !TAB_DOM_NAMES.has(w.name));
}

// 被连线控件（含转成输入口的 widget）跨页常显，避免连线端点凭空消失
function widgetHasLink(node, w) {
  if (w?.link != null) return true;
  const inp = (node?.inputs || []).find((i) => i?.name === w?.name);
  return inp?.link != null;
}

function setWidgetTabHidden(node, w, hidden) {
  const map = node._odWcTabVis || (node._odWcTabVis = new Map());
  if (!map.has(w)) {
    const s = w?._visibility?.surfaces || {};
    map.set(w, {
      canvas: s.canvas ?? "shown",
      vueNode: s.vueNode ?? "shown",
      panel: s.panel ?? "shown",
      // options.surfaces 也要记原值：Nodes 2.0 一旦 options 变动就会按它重算可见性
      optSurfaces: w?.options?.surfaces ? { ...w.options.surfaces } : null,
    });
  }
  const vis = w._visibility || (w._visibility = {});
  vis.surfaces = vis.surfaces || {};
  // 双写：_visibility 是可见性判定的即时状态，options.surfaces 是 Nodes 2.0 重算时的依据。
  // 只写 _visibility 时，任何一次 options 改动（如 setWidgetOptions 换下拉选项）都会让控件「复活」。
  if (hidden) {
    vis.surfaces.canvas = "never";
    vis.surfaces.vueNode = "never";
    vis.surfaces.panel = "never";
    try {
      if (w.options) w.options.surfaces = { canvas: "shown", vueNode: "never", panel: "never" };
    } catch (_) {}
    node._odWcTabHidden?.add(w);
  } else {
    const o = map.get(w);
    vis.surfaces.canvas = o.canvas;
    vis.surfaces.vueNode = o.vueNode;
    vis.surfaces.panel = o.panel;
    try {
      if (w.options) {
        if (o.optSurfaces) w.options.surfaces = { ...o.optSurfaces };
        else delete w.options.surfaces;
      }
    } catch (_) {}
    node._odWcTabHidden?.delete(w);
  }
}

// 状态面板 + 8 个按钮只在第一页出现
function setPanelTabHidden(node, p, hidden) {
  p.pageHidden = !!hidden;
  const w = p.widget;
  if (w) {
    if (!p._tabVisOrig) {
      const s = w._visibility?.surfaces || {};
      p._tabVisOrig = {
        canvas: s.canvas ?? "shown",
        vueNode: s.vueNode ?? "shown",
        panel: s.panel ?? "shown",
      };
    }
    const vis = w._visibility || (w._visibility = {});
    vis.surfaces = vis.surfaces || {};
    if (hidden) {
      vis.surfaces.canvas = "never";
      vis.surfaces.vueNode = "never";
      vis.surfaces.panel = "never";
    } else {
      Object.assign(vis.surfaces, p._tabVisOrig);
    }
  }
  p.root.style.display = hidden ? "none" : "";
  if (!hidden) {
    applyPanelRootH(p);
    renderStatus(node);
  }
  node.graph?.setDirtyCanvas?.(true, true);
}

function applyTabPage(node, page) {
  const tab = currentPageId({ odWcTab: page });
  node.properties = node.properties || {};
  node.properties[TAB_PROP] = tab;
  node._odWcTabHidden = node._odWcTabHidden || new Set();
  // 「选择 LoRA」树形下拉按钮的行为随 lora_mode 变化（自定义列表/固定/目录类/不使用），
  // 所以不再按模式隐藏它，只隐藏被它代理的两个内部值（lora_dir / lora_name）。
  for (const w of tabWidgets(node)) {
    const owner = pageOfWidget(w.name);
    const forced = HIDDEN_WIDGETS.includes(w.name);
    // 未登记的控件保持常显（宁可不分页，也不能把参数藏没）
    const hidden = (!widgetHasLink(node, w))
      && (forced || (!!owner && owner !== tab));
    setWidgetTabHidden(node, w, hidden);
  }
  if (node._odWc) setPanelTabHidden(node, node._odWc, tab !== "main");
  syncLoraCurVisibility(node);
  node._odWcTabs?.renderButtons?.();
  assertTabsVisible(node);
  node.graph?.setDirtyCanvas?.(true, true);
}

function recordPageHeight(node, page, height) {
  const raw = Number.isFinite(Number(height)) ? Number(height) : Number(node.size?.[1] ?? 0);
  const h = Math.round(raw || 0);
  if (!h) return;
  node.properties = node.properties || {};
  const m = node.properties[TAB_H_PROP] || (node.properties[TAB_H_PROP] = {});
  m[pageHeightKey(page)] = h;
}

// 目标页高度：有记录用记录，但绝不低于当前可见控件的最小高（标签栏/底部按钮不被裁）
function computePageTarget(node, page) {
  let minH = 0;
  try {
    minH = Math.round(Number((node.computeSize?.() || [])[1]) || 0);
  } catch (_) {}
  const remembered = Math.round(Number(node.properties?.[TAB_H_PROP]?.[pageHeightKey(page)]) || 0);
  return pageTargetH({ remembered, minH });
}

function applyPageSize(node, page) {
  const target = computePageTarget(node, page);
  if (!target) return;
  const w = Math.max(1, Math.round(Number(node.size?.[0]) || 0));
  node._odWcTabProg = (Number(node._odWcTabProg) || 0) + 1;
  try {
    if (Math.round(Number(node.size?.[1]) || 0) !== target) node.setSize([w, target]);
  } finally {
    node._odWcLastH = Math.round(Number(node.size?.[1]) || 0);
    setTimeout(() => {
      node._odWcTabProg = Math.max(0, (Number(node._odWcTabProg) || 0) - 1);
    }, 0);
  }
}

function setTabPage(node, page) {
  const next = currentPageId({ odWcTab: page });
  const cur = currentPageId(node.properties);
  if (next === cur) {
    node._odWcTabs?.renderButtons?.();
    return;
  }
  if (!odWcPointerDown && !(Number(node._odWcTabProg) || 0)) {
    recordPageHeight(node, cur, node.size?.[1]);   // 离开前先把当前页真实高度落账
  }
  applyTabPage(node, next);
  applyPageSize(node, next);
  node.graph?.setDirtyCanvas?.(true, true);
}

// 标签栏永远可见：Nodes 2.0 会按 options 重算可见性，这里钉死三面并归零 advanced，
// 每次切页/加载/引擎切换后重新断言（与 image_cache.js 的 assertTabVisible 同款）。
function assertTabsVisible(node) {
  const w = node?._odWcTabs?.widget;
  if (!w) return;
  try { w.advanced = false; } catch (_) {}
  try {
    if (w.options) {
      w.options.advanced = false;
      w.options.surfaces = { canvas: "shown", vueNode: "shown", panel: "never" };
    }
  } catch (_) {}
  const vis = w._visibility || (w._visibility = {});
  vis.surfaces = vis.surfaces || {};
  vis.surfaces.canvas = "shown";
  vis.surfaces.vueNode = "shown";
  vis.surfaces.panel = "never";
}

function createTabsWidget(node) {
  ensureStyle();
  const bar = document.createElement("div");
  bar.className = "od-wc-tabs";
  const buttons = {};
  for (const pg of PAGES) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = pg.label;
    b.title = pg.title || pg.label;   // 悬停说明这一页放什么（两引擎都显示原生 tooltip）
    b.dataset.page = pg.id;
    const stop = (ev) => ev.stopPropagation();
    b.addEventListener("pointerdown", stop);
    b.addEventListener("mousedown", stop);
    b.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();      // 不触发节点选中/拖动
      setTabPage(node, pg.id);
    });
    buttons[pg.id] = b;
    bar.appendChild(b);
  }

  const widget = node.addDOMWidget("0daye_wctabs", "wctabs", bar, {
    serialize: false,
    hideOnZoom: false,
    hideInPanel: true,
    margin: 0,
    getMinHeight: () => TAB_H,
  });
  try {
    const vis = widget._visibility || (widget._visibility = {});
    vis.surfaces = vis.surfaces || {};
    vis.surfaces.panel = "never";
  } catch (_) {}
  // 双引擎：旧版浮层给固定 min=max 行高；Vue 下返回 null（hasLayoutSize=false → min-content 行）
  Object.defineProperty(widget, "computeLayoutSize", {
    configurable: true,
    get() {
      return isVueNodes() ? null : () => ({ minHeight: TAB_H, maxHeight: TAB_H, minWidth: 1 });
    },
    set() {},
  });
  Object.defineProperty(widget, "computeSize", {
    configurable: true,
    get() {
      return isVueNodes() ? (w) => [w ?? 1, TAB_H] : undefined;
    },
    set() {},
  });
  // 标签栏固定在最前（serialize:false，不占 widgets_values 槽位）
  const arr = node.widgets || [];
  const idx = arr.indexOf(widget);
  if (idx > 0) {
    arr.splice(idx, 1);
    arr.splice(0, 0, widget);
  }

  node._odWcTabs = {
    widget,
    renderButtons() {
      const cur = currentPageId(node.properties);
      for (const pg of PAGES) buttons[pg.id]?.classList.toggle("on", cur === pg.id);
    },
    syncPanels() {
      applyTabPage(node, currentPageId(node.properties));
    },
    init(restore) {
      assertTabsVisible(node);
      if (restore && !odWcPointerDown) recordPageHeight(node, currentPageId(node.properties), node.size?.[1]);
      applyTabPage(node, currentPageId(node.properties));
      applyPageSize(node, currentPageId(node.properties));
    },
    replay() {
      assertTabsVisible(node);
      applyTabPage(node, currentPageId(node.properties));
      applyPageSize(node, currentPageId(node.properties));
      node.graph?.setDirtyCanvas?.(true, true);
    },
  };
  assertTabsVisible(node);
  node._odWcTabs.renderButtons();
  createLoraCurWidget(node);
  return widget;
}

// ================================================================ LoRA 页只读行
// 「当前：…」原来是底部状态面板里的一行。现在只在 LoRA 页显示，且紧贴「选择 LoRA」下拉下方：
//   · 独立 DOM widget（serialize:false → 不占 widgets_values 槽位，老工作流照旧读）；
//   · 其它页 display:none + 行高归 0（旧 canvas 给 computeLayoutSize 0、Vue 下 min-content 行自然塌陷）
//     → 不显示、也不占位、不撑高节点；
//   · 文案是 core 的纯函数 loraCurrentLine/loraStatusText，这里只负责取控件值 + 写 DOM。
const LORA_CUR_H = 19; // 单行高度（与 CSS line-height/height 一致）
const LORA_CUR_NAME = "0daye_wcloracur";

function isLoraPage(node) {
  return currentPageId(node?.properties) === "lora";
}

function createLoraCurWidget(node) {
  if (node._odWcLoraCur) return node._odWcLoraCur.widget;
  ensureStyle();
  const el = document.createElement("div");
  el.className = "od-wc-loracur";
  el.style.display = "none"; // 默认（非 LoRA 页）不显示、不占位
  const widget = node.addDOMWidget(LORA_CUR_NAME, "wcloracur", el, {
    serialize: false,
    hideOnZoom: false,
    hideInPanel: true,
    margin: 0,
    getMinHeight: () => (isLoraPage(node) ? LORA_CUR_H : 0),
  });
  try {
    const vis = widget._visibility || (widget._visibility = {});
    vis.surfaces = vis.surfaces || {};
    vis.surfaces.panel = "never";
  } catch (_) {}
  // 双引擎：旧版按当前页给 0/19 的固定行高；Vue 下返回 null（min-content 行，
  // 元素 display:none 时该行自然为 0，不产生空白带）
  Object.defineProperty(widget, "computeLayoutSize", {
    configurable: true,
    get() {
      if (isVueNodes()) return null;
      return () => {
        const h = isLoraPage(node) ? LORA_CUR_H : 0;
        return { minHeight: h, maxHeight: h, minWidth: 1 };
      };
    },
    set() {},
  });
  Object.defineProperty(widget, "computeSize", {
    configurable: true,
    get() {
      if (!isVueNodes()) return undefined;
      return (w) => [w ?? 1, isLoraPage(node) ? LORA_CUR_H : 0];
    },
    set() {},
  });
  // 插到「选择 LoRA」下拉的正下方（serialize:false，不影响 widgets_values 顺序）
  const arr = node.widgets || [];
  const idx = arr.indexOf(widget);
  if (idx >= 0) arr.splice(idx, 1);
  const lp = arr.findIndex((w) => w?.name === "lora_pick");
  arr.splice(lp >= 0 ? lp + 1 : arr.length, 0, widget);
  node._odWcLoraCur = { widget, el };
  syncLoraCurVisibility(node);
  renderLoraCur(node);
  return widget;
}

// 只读行只在 LoRA 页存在：其它页连可见性带行高一起收掉
function syncLoraCurVisibility(node) {
  const cur = node?._odWcLoraCur;
  if (!cur) return;
  const show = isLoraPage(node);
  cur.el.style.display = show ? "" : "none";
  const w = cur.widget;
  if (!w) return;
  // 双写 _visibility 与 options.surfaces（Nodes 2.0 每次 options 变动都会重算可见性）
  const vis = w._visibility || (w._visibility = {});
  vis.surfaces = vis.surfaces || {};
  vis.surfaces.canvas = show ? "shown" : "never";
  vis.surfaces.vueNode = show ? "shown" : "never";
  vis.surfaces.panel = "never";
  try {
    if (w.options) {
      w.options.surfaces = {
        canvas: show ? "shown" : "never",
        vueNode: show ? "shown" : "never",
        panel: "never",
      };
    }
  } catch (_) {}
}

function renderLoraCur(node) {
  const cur = node?._odWcLoraCur;
  if (!cur?.el) return;
  const text = loraCurrentLine({
    page: currentPageId(node.properties),
    loraMode: wv(node, "lora_mode", "不使用"),
    loraName: wv(node, "lora_name", ""),
    loraDir: wv(node, "lora_dir", "（全部）"),
    loraCustom: wv(node, "lora_custom", ""),
    lastAdded: node._odWc?.lastCustom || "",
  });
  if (cur.el.textContent !== text) cur.el.textContent = text;
  if (cur.el.title !== text) cur.el.title = text;
  cur.el.classList.toggle("od-wc-loracur-warn", /未选|不挂/.test(text));
}

// 手势标志 + 松手统一校正（两引擎通用，不必知道 resize 手柄在哪）
function installGestureFlag() {
  if (installGestureFlag.done) return;
  installGestureFlag.done = true;
  const settle = () => {
    odWcPointerDown = false;
    for (const n of nodesOfType()) {
      try {
        if (!n._odWcTabs) continue;
        if (Number(n._odWcTabProg) || 0) continue;
        recordPageHeight(n, currentPageId(n.properties), n.size?.[1]);
      } catch (_) {}
    }
  };
  window.addEventListener("pointerdown", () => { odWcPointerDown = true; }, true);
  window.addEventListener("pointerup", settle, true);
  window.addEventListener("pointercancel", settle, true);
}

// 尺寸记账：onResize + onDrawForeground 兜底（拖拽中不写，程序化 setSize 期间不写）
function installTabSizeHooks(node) {
  if (node._odWcTabSizeHooked) return;
  node._odWcTabSizeHooked = true;
  const prevResize = node.onResize;
  node.onResize = function (size) {
    const r = prevResize?.apply(this, arguments);
    try {
      if (!odWcPointerDown && !(Number(this._odWcTabProg) || 0)) {
        const h = Number.isFinite(Number(size?.[1])) ? Number(size[1]) : this.size?.[1];
        this._odWcLastH = Math.round(Number(this.size?.[1]) || 0);
        recordPageHeight(this, currentPageId(this.properties), h);
      }
    } catch (_) {}
    return r;
  };
  const prevDraw = node.onDrawForeground;
  node.onDrawForeground = function () {
    try {
      if (!odWcPointerDown && !(Number(this._odWcTabProg) || 0)) {
        const h = Math.round(Number(this.size?.[1]) || 0);
        if (h && h !== this._odWcLastH) {
          this._odWcLastH = h;
          recordPageHeight(this, currentPageId(this.properties), h);
        }
      }
    } catch (_) {}
    return prevDraw?.apply(this, arguments);
  };
}

// ---------------------------------------------------------------- 批次暂停 / 继续 / 放弃
// ComfyUI 没有「暂停队列」：中断当前后 pending 会立刻接着跑。所以暂停 = 把本批剩余项
// 撤出队列 + 落快照（后端 wildcard_batches.json），继续 = 原样放回（prompt_id / 序号 / 种子都不变）。
function batchStateOf(node) {
  const b = node?.properties?.[BATCH_PROP] || null;
  const paused = b?.paused || null;
  return {
    batchId: b?.id || "",
    total: Number(b?.total) || 0,
    startCursor: Number(b?.startCursor) || 0,
    sent: Array.isArray(b?.sent) ? b.sent : [],
    paused: !!paused,
    pausedAt: Number(paused?.at) || 0,
    done: Array.isArray(paused?.done) ? paused.done : [],
    pendingCount: Number(paused?.pendingCount) || 0,
  };
}

// 指纹：模板 + 种子 + 取值方式（暂停后改过就知道对不上）
function batchFingerprint(node) {
  const s = [wv(node, "template", ""), String(wv(node, "seed", "")),
             pickModeOf(node)].join("\u0001");
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = (h * 0x01000193) >>> 0;
  }
  return h.toString(16);
}

function updateBatchUi(node) {
  const st = node?._odWc;
  if (!st || !st.b) return null;
  const s = batchStateOf(node);
  const waiting = !!st.pause?.waiting;
  const paused = !waiting && s.paused;
  const info = st.pause?.info || null;
  const pending = paused ? s.pendingCount : (Number(info?.pending) || 0);
  const btns = batchButtonState({
    hasBatch: !!s.batchId, paused, pending,
    running: waiting ? (Number(info?.running) || 0) : 0,
    busy: !!st.busy,
  });
  st.b.pause.disabled = !(btns.pause || waiting);
  st.b.pause.textContent = waiting ? "等待当前完成…（点此立即中断）" : "暂停本批";
  st.b.resume.disabled = !btns.resume;
  st.b.abandon.disabled = !btns.abandon;
  const lock = paused || waiting || !!st.busy;
  for (const k of ["queue", "stopAll", "stopCur", "clean"]) {
    if (st.b[k]) st.b[k].disabled = lock;
  }
  return s;
}

async function fetchBatchProgress(node, batchId, sent) {
  const ids = (sent || []).slice(0, 400).join(",");
  const q = `batch_id=${encodeURIComponent(batchId)}&node=${encodeURIComponent(node.id)}`
    + (ids ? `&sent=${encodeURIComponent(ids)}` : "");
  const r = await app.api.fetchApi(`/comfy_0DAYE/wildcard/batch/progress?${q}`);
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return await r.json();
}

async function pauseBatch(node, btn) {
  const st = node._odWc;
  const s = batchStateOf(node);
  if (!s.batchId) {
    notify(node, guardText({
      current: "还没有排过队", expected: "本节点存在一个已排队的批次",
      where: "先点「批量排队」排一次，再点「暂停本批」",
    }));
    return;
  }
  if (st.pause?.waiting) {           // 等待中再点一次 = 立即中断当前那条后暂停
    await doPause(node, true);
    return;
  }
  if (s.paused) {
    notify(node, "本批已暂停：点「继续本批」接着跑，或点「放弃本批」删掉剩余快照");
    return;
  }
  let prog = null;
  try {
    prog = await fetchBatchProgress(node, s.batchId, s.sent);
  } catch (e) {
    notify(node, `取本批进度失败：${e?.message || e}（将按界面上的估算暂停）`);
  }
  const info = {
    batchId: s.batchId,
    total: Number(prog?.total) || s.total,
    done: Number(prog?.doneCount) || 0,
    doneList: Array.isArray(prog?.done) ? prog.done : [],
    running: Number(prog?.runningCount) || 0,
    pending: Number(prog?.pendingCount) || 0,
  };
  const ok = window.confirm(pauseConfirmText({
    total: info.total, done: info.done, running: info.running || 1, pending: info.pending,
  }));
  if (!ok) return;
  st.pause = { waiting: true, timer: 0, info, ticks: 0 };
  notify(node, `正在等待当前任务完成…（本批剩余 ${info.pending} 条，完成后自动暂停）`);
  updateBatchUi(node);
  pollPause(node);
}

function pollPause(node) {
  const st = node._odWc;
  if (!st?.pause?.waiting) return;
  st.pause.timer = setTimeout(async () => {
    const s = batchStateOf(node);
    try {
      const prog = await fetchBatchProgress(node, st.pause.info?.batchId || s.batchId, s.sent);
      st.pause.info = {
        batchId: s.batchId,
        total: Number(prog.total) || s.total,
        done: Number(prog.doneCount) || 0,
        doneList: Array.isArray(prog.done) ? prog.done : [],
        running: Number(prog.runningCount) || 0,
        pending: Number(prog.pendingCount) || 0,
      };
      st.pause.ticks = (st.pause.ticks || 0) + 1;
      updateBatchUi(node);
      renderStatus(node);
      if (!st.pause.info.running) {
        await doPause(node, false);
        return;
      }
      if (st.pause.ticks > 400) {     // ≈10 分钟
        st.pause.waiting = false;
        updateBatchUi(node);
        notify(node, "等待当前任务已超过 10 分钟：可再点「暂停本批」立即中断当前任务后暂停");
        return;
      }
    } catch (e) {
      st.pause.waiting = false;
      updateBatchUi(node);
      notify(node, `暂停轮询失败：${e?.message || e}（队列未改动，可重试）`);
      return;
    }
    pollPause(node);
  }, PAUSE_POLL_MS);
}

async function doPause(node, interrupt) {
  const st = node._odWc;
  const s = batchStateOf(node);
  const info = st.pause?.info || {};
  if (st.pause?.timer) { clearTimeout(st.pause.timer); st.pause.timer = 0; }
  if (st.pause) st.pause.waiting = false;
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/wildcard/batch/pause", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        batch_id: s.batchId,
        node: node.id,
        done: info.doneList || [],
        fingerprint: batchFingerprint(node),
        total: info.total || s.total,
        start_cursor: s.startCursor,
        include_running: !!interrupt,
      }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d?.ok === false) throw new Error(d?.error || `HTTP ${r.status}`);
    node.properties = node.properties || {};
    const b = node.properties[BATCH_PROP] || {};
    b.paused = {
      at: Date.now() / 1000,
      done: Array.isArray(info.doneList) ? info.doneList : [],
      pendingCount: Number(d.paused) || 0,
    };
    b.fingerprint = batchFingerprint(node);
    node.properties[BATCH_PROP] = b;
    st.batch = b;
    st.pause = { waiting: false, timer: 0, info: null, ticks: 0 };
    notify(node, `已暂停：剩余 ${Number(d.paused) || 0} 条已移出队列并保存快照（已完成 ${b.paused.done.length} 条不会重跑）；点「继续本批」接着跑`);
    renderStatus(node);
    updateBatchUi(node);
  } catch (e) {
    notify(node, `暂停失败：${e?.message || e}（队列未被改动，可重试）`);
    updateBatchUi(node);
  }
}

async function resumeBatchFn(node, btn) {
  const st = node._odWc;
  const s = batchStateOf(node);
  if (!s.paused) {
    notify(node, guardText({
      current: "本批没有暂停快照", expected: "先暂停本批",
      where: "点「暂停本批」把剩余项保存后，再来「继续本批」",
    }));
    return;
  }
  const b = node.properties?.[BATCH_PROP] || {};
  const fpNow = batchFingerprint(node);
  const fpOld = b.fingerprint || "";
  const mismatch = !!fpOld && fpOld !== fpNow;
  let text = resumeConfirmText({ total: s.total, done: s.done.length, pending: s.pendingCount });
  if (mismatch) {
    text += "\n\n注意：模板/词库/种子已改动；继续仍按暂停时的内容原样重放。想用新设置请先「放弃本批」。";
  }
  if (!window.confirm(text)) return;
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/wildcard/batch/resume", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ batch_id: s.batchId, node: node.id }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d?.ok === false) throw new Error(d?.error || `HTTP ${r.status}`);
    b.paused = null;
    node.properties[BATCH_PROP] = b;
    st.batch = b;
    notify(node, `已恢复 ${Number(d.resumed) || 0} 条排队（跳过 ${Number(d.skipped) || 0} 条已在队列），批内顺序与序号保持不变`);
    renderStatus(node);
    updateBatchUi(node);
    if (mismatch) notify(node, "提示：本次按暂停时的旧内容重放；想用新设置请先「放弃本批」再重新排队");
  } catch (e) {
    notify(node, `继续失败：${e?.message || e}（快照仍在，可重试）`);
    updateBatchUi(node);
  }
}

async function abandonBatchFn(node, btn) {
  const st = node._odWc;
  const s = batchStateOf(node);
  if (!s.paused) {
    notify(node, guardText({
      current: "本批没有暂停快照", expected: "先暂停本批",
      where: "只有暂停中的批次才需要放弃",
    }));
    return;
  }
  if (!window.confirm(abandonConfirmText({ done: s.done.length, pending: s.pendingCount }))) return;
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/wildcard/batch/abandon", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ batch_id: s.batchId, node: node.id }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d?.ok === false) throw new Error(d?.error || `HTTP ${r.status}`);
    const b = node.properties?.[BATCH_PROP] || {};
    b.paused = null;
    node.properties[BATCH_PROP] = b;
    st.batch = b;
    notify(node, `已放弃本批：删除剩余 ${s.pendingCount} 条快照（已完成 ${s.done.length} 条保留）`);
    renderStatus(node);
    updateBatchUi(node);
  } catch (e) {
    notify(node, `放弃失败：${e?.message || e}`);
    updateBatchUi(node);
  }
}

function attachPanel(node) {
  if (node._odWc) {
    lockWidgetWidth(node._odWc.widget);
    pinRootW(node, node._odWc);
    return;
  }
  // 构建期防重入：onNodeCreated / onAdded / configure 可能连着来，
  // 半途抛错时把 _odWc 清掉，下一次还能重建（否则会留下「有面板没按钮」的死状态）
  if (node._odWcBuilding) return;
  node._odWcBuilding = true;
  try {
    attachPanelInner(node);
  } catch (e) {
    try { node._odWc = null; } catch (_) {}
    try { console.error("[0daye/wc] 面板构建失败（下次加载工作流会重建）", e); } catch (_) {}
  } finally {
    node._odWcBuilding = false;
  }
}

function attachPanelInner(node) {
  const p = makePanel();
  p.h = readStoredPanelH(node);
  p.stat = {};
  p.countSeq = 0;
  p.countTimer = 0;
  p.statusEl = p.status;
  node._odWc = p;
  // 初始层标记：两个逐级下拉都从「根」开始（真实清单由 scheduleRefresh 拉取后铺开）
  p.cwd = { add: "", lora: "" };
  p.levelCache = {};
  p.optSig = {};

  const widget = node.addDOMWidget("0daye_wcpanel", "wcpanel", p.root, {
    serialize: false,
    hideOnZoom: false,
    getMinHeight: () => PANEL_MIN,
  });
  // 双引擎高度策略见文件头，与 history_panel.js 完全一致
  let lastLayoutSize = null;
  Object.defineProperty(widget, "computeLayoutSize", {
    configurable: true,
    get() {
      if (!isVueNodes()) {
        lastLayoutSize = () => ({ minHeight: p.h, maxHeight: p.h, minWidth: 1 });
      } else {
        lastLayoutSize = null;
      }
      return lastLayoutSize;
    },
    set() {},
  });
  Object.defineProperty(widget, "computeSize", {
    configurable: true,
    get() {
      if (isVueNodes()) return (w) => [w ?? 1, p.h];
      return undefined;
    },
    set() {},
  });
  applyPanelRootH(p);
  p.widget = widget;
  pinRootW(node, p);
  lockWidgetWidth(widget);

  const reflow = () => {
    pinRootW(node, p);
    const nw = Math.round(Number(node.size?.[0])) || 0;
    if (nw >= 80 && widget.width !== nw) widget.width = nw;
  };
  installPanelResync(node, reflow);
  if (!node._odWcWidthHook) {
    node._odWcWidthHook = true;
    const prevResize = node.onResize;
    node.onResize = function () {
      const r = prevResize?.apply(this, arguments);
      try { reflow(); } catch (_) {}
      return r;
    };
  }
  attachResizeGrip(node, p);

  // 按钮：刷新词库 / 重新统计 / 重置轮转 / 批量排队｜停止本批 / 仅停当前 / 清理上批 / 删同节点项
  const bRefresh = makeBtn("刷新词库", "重新扫描所有词库根目录（默认目录 / 插件自带 / 自定义根）");
  const bCount = makeBtn("重新统计", "重新统计结构组合数与本批条数");
  const bReset = makeBtn("重置轮转", "清空本节点的顺序/轮转游标（顺序、逐行推进从第一行重来）");
  const bQueue = makeBtn("批量排队", "按「全部(批量)」逐条排队执行（派发模式）");
  const bStopAll = makeBtn("停止本批", "停止本批并清空剩余任务（只删本批）", true);
  const bStopCur = makeBtn("仅停当前", "只中断当前正在执行的那一条（剩余保留）", true);
  const bClean = makeBtn("清理上批", "清理上一次批次的剩余排队项（按批次 id 精确删除）", true);
  const bSib = makeBtn("删同节点项", "手动列出并删除同节点、无批次标记的历史排队项", true);
  for (const b of [bRefresh, bCount, bReset, bQueue, bStopAll, bStopCur, bClean, bSib]) {
    b.addEventListener("pointerdown", (ev) => ev.stopPropagation());
    p.btns.appendChild(b);
  }
  // 第二行：暂停 / 继续 / 放弃（暂停只把剩余项撤出队列，已完成的不重跑）
  p.btns2 = document.createElement("div");
  p.btns2.className = "od-wc-btns od-wc-btns2";
  const bPause = makeBtn("暂停本批", "把本批剩余项移出队列并保存快照（默认等当前这一条跑完）");
  const bResume = makeBtn("继续本批", "把暂停时保存的剩余项原样放回队列（序号/种子/内容都不变）");
  const bAbandon = makeBtn("放弃本批", "删除暂停快照，剩余项不再执行（已完成的不受影响）", true);
  for (const b of [bPause, bResume, bAbandon]) {
    b.addEventListener("pointerdown", (ev) => ev.stopPropagation());
    p.btns2.appendChild(b);
  }
  p.root.insertBefore(p.btns2, p.grip);
  p.b = {
    refresh: bRefresh, count: bCount, reset: bReset, queue: bQueue,
    stopAll: bStopAll, stopCur: bStopCur, clean: bClean, sib: bSib,
    pause: bPause, resume: bResume, abandon: bAbandon,
  };
  bRefresh.addEventListener("click", (ev) => {
    ev.stopPropagation();
    if (!p.busy) refreshDirs(node, true, false);
  });
  bCount.addEventListener("click", (ev) => { ev.stopPropagation(); if (!p.busy) scheduleCount(node, 0); });
  bReset.addEventListener("click", (ev) => { ev.stopPropagation(); if (!p.busy) resetRotation(node, bReset); });
  // 点一次就在控制台留一行参数与分支（自证卡在哪一步），异常也不再静默
  bQueue.addEventListener("click", (ev) => {
    ev.stopPropagation();
    try {
      console.debug("[0daye/wc] 点击「批量排队」", {
        pickRaw: wv(node, "pick_mode", ""), pick: pickModeOf(node),
        batch: node._odWc?.stat?.batch, busy: !!node._odWc?.busy,
      });
    } catch (_) {}
    queueBatch(node, bQueue).catch((e) => {
      try { console.error("[0daye/wc] queueBatch 异常", e); } catch (_) {}
      notify(node, `批量排队出现异常：${e?.message || e}（控制台有堆栈，可直接反馈这行）`);
    });
  });
  bStopAll.addEventListener("click", (ev) => {
    ev.stopPropagation();
    cancelBatch(node, "remaining", bStopAll, "cur").catch((e) => notify(node, `停止本批失败：${e?.message || e}`));
  });
  bStopCur.addEventListener("click", (ev) => {
    ev.stopPropagation();
    cancelBatch(node, "current", bStopCur, "cur").catch((e) => notify(node, `仅停当前失败：${e?.message || e}`));
  });
  bClean.addEventListener("click", (ev) => {
    ev.stopPropagation();
    cancelBatch(node, "remaining", bClean, "last").catch((e) => notify(node, `清理上批失败：${e?.message || e}`));
  });
  bSib.addEventListener("click", (ev) => {
    ev.stopPropagation();
    cleanSiblings(node, bSib).catch((e) => notify(node, `删同节点项失败：${e?.message || e}`));
  });
  bPause.addEventListener("click", (ev) => {
    ev.stopPropagation();
    try {
      console.debug("[0daye/wc] 点击「暂停本批」", {
        waiting: !!node._odWc?.pause?.waiting,
        batch: node.properties?.[BATCH_PROP] || null,
      });
    } catch (_) {}
    pauseBatch(node, bPause).catch((e) => notify(node, `暂停异常：${e?.message || e}`));
  });
  bResume.addEventListener("click", (ev) => {
    ev.stopPropagation();
    resumeBatchFn(node, bResume).catch((e) => notify(node, `继续异常：${e?.message || e}`));
  });
  bAbandon.addEventListener("click", (ev) => {
    ev.stopPropagation();
    abandonBatchFn(node, bAbandon).catch((e) => notify(node, `放弃异常：${e?.message || e}`));
  });

  renderStatus(node);
  updateBatchUi(node);
}

// 「提示词模板」多行输入框默认只有 2 行高（前端 textareaFloor 的下限）→ 用前端 measureWidget
// 认的 computeLayoutSize 把最小高度抬到 templateMinH()（growable 行），节点整体随之变高；
// 用户拖高节点时文本区还能继续长，封顶 TEMPLATE_MAX_H。
// 行高与前端 textareaFloor 完全同源：1.5 × Comfy.TextareaWidget.FontSize（默认 10 → 15px/行），
// 所以「再矮 2 行」在任何字号设置下都是精确的 2 行；同时不低于前端下限，避免被前端顶回去造成回弹。
function textareaLineH() {
  let fs = 10;
  try {
    const n = Number(app?.ui?.settings?.getSettingValue?.("Comfy.TextareaWidget.FontSize"));
    if (Number.isFinite(n) && n > 0) fs = n;
  } catch (_) {}
  return 1.5 * fs;
}

function templateMinH() {
  const lineH = textareaLineH();
  const floor = 24 + 2 * lineH + 8; // headerHeight + 2 行 + paddingBottom（前端 textareaMinHeight）
  return Math.max(Math.round(floor), Math.round(TEMPLATE_MIN_H - TEMPLATE_CUT_LINES * lineH));
}

function enlargeTemplate(node) {
  const w = widgetOf(node, "template");
  if (!w || w._odWcTall) return;
  w._odWcTall = true;
  try {
    Object.defineProperty(w, "computeLayoutSize", {
      configurable: true,
      value: () => ({ minHeight: templateMinH(), maxHeight: TEMPLATE_MAX_H, minWidth: 1 }),
    });
  } catch (_) {}
}

// 值变化 → 去抖重新统计（多行文本框没有稳定回调，仍靠按钮兜底）
function hookWidgets(node) {
  if (node._odWcHooked) return;
  node._odWcHooked = true;
  enlargeTemplate(node);
  for (const nm of ["template", "add_wildcard", "pick_mode", "lora_pick",
                    "batch_source", "line_index", "max_tasks", "max_depth", "lora_mode", "lora_dir",
                    "lora_custom"]) {
    const w = widgetOf(node, nm);
    if (!w || w._odWcWrapped) continue;
    w._odWcWrapped = true;
    const orig = w.callback;
    w.callback = function () {
      const r = typeof orig === "function" ? orig.apply(this, arguments) : undefined;
      try {
        if (nm === "add_wildcard") {
          // 目录逐级下拉：▸ 目录=进入下一层（不写值）；↑ 返回上级=回上层；
          // 其余（文件 / 目录的「（整个目录）」叶子）=插入 __路径__ + 逗号，再跳回空占位。
          const st = node._odWc;
          if (st?.addingWildcard) return r;
          const v = wv(node, "add_wildcard", "");
          if (v) {
            const nav = navTarget(v, { upText: NAV_UP, dirPrefix: NAV_DIR_PREFIX });
            if (nav) {
              const dir = nav.up ? parentDir(st?.cwd?.add || "") : nav.dir;
              gotoLevel(node, "add", dir);
              const msg = nav.up ? `已返回上级：${dir || "（根）"}` : `已进入目录：${dir}`;
              if (st) st.last = msg;
              toastMsg(node, `${msg}（点「${NAV_UP}」可回上层）`, "info");
              renderStatus(node);
              return r;
            }
            const suffix = "/" + WHOLE_DIR;
            const path = v.endsWith(suffix) ? v.slice(0, -suffix.length) : v;
            insertWildcard(node, path);
            // 复位到空占位：写值 + 重铺选项（新数组）保证双引擎下拉都回到空
            if (st) st.addingWildcard = true;
            try {
              setWidgetValue(node, "add_wildcard", "");
              const w = widgetOf(node, "add_wildcard");
              if (w?.options) w.options.values = (st?.addWildcardOptions || [""]).slice();
            } finally { if (st) st.addingWildcard = false; }
          }
          return r;
        }
        if (nm === "lora_pick") {
          // 逐级下拉：点目录=进入下一层，点文件/整目录叶子按当前 lora_mode 写值，本身已处理完
          pickLora(node);
          return r;
        }
        scheduleCount(node);
        // 手动编辑自定义列表 → 清掉「最近追加」，只读状态行回到「自定义列表 N 项」
        if (nm === "lora_custom" && node._odWc) node._odWc.lastCustom = "";
        renderStatus(node);
        // LoRA 模式变化会改变「选择 LoRA」下拉的行为与提示 → 重算页高并刷新提示/本层选项
        if (nm === "lora_mode") {
          const page = currentPageId(node.properties);
          applyTabPage(node, page);
          applyPageSize(node, page);
          applyListOptions(node);   // 只换本层选项（清单走共享缓存，不重复请求）
          const hint = loraPickHint(wv(node, "lora_mode", "不使用"));
          if (node._odWc) node._odWc.last = hint;
          toastMsg(node, hint, "info");
          renderStatus(node);
        }
      } catch (_) {}
      return r;
    };
  }
}

// —— advanced 折叠标记兜底（与 history_panel.js 同因同解，勿删）——
// 后端已声明 advanced=True，但新前端转换层对本插件部分节点会丢该标记；
// options.advanced 对齐正常路径，_visibility.surfaces 是可见性判定实际消费的即时状态。
// canvas 必须保持 'shown'（旧版点击命中共用该面），写 'advanced' 会导致「画得出但点不动」。
const ADV_WIDGETS = [
  "batch_source", "line_index", "state_key", "max_depth", "sequence_scope",
  "lora_count_mode", "lora_count_min", "lora_count_max", "lora_weight_min",
  "lora_weight_max", "lora_weights", "lora_weight_jitter", "lora_trigger_sep",
  "lora_clip_weight", "lora_seed_offset", "dispatch_index",
  "dispatch_mode", "auto_clean_stop", "auto_clean_error",
];
function applyAdvancedFallback(node) {
  for (const nm of ADV_WIDGETS) {
    const w = widgetOf(node, nm);
    if (!w) continue;
    if (node._odWcTabHidden?.has(w)) continue; // 分页隐藏优先，别把隐藏控件重新点亮
    if (w.options) w.options.advanced = true;
    const vis = w._visibility ?? w.visibility;
    if (vis?.surfaces) {
      vis.surfaces.canvas = "shown";
      vis.surfaces.vueNode = "advanced";
      vis.surfaces.panel = "advanced";
    }
  }
}

function nodeOf(id) {
  try {
    return app.graph?.getNodeById?.(id) ?? app.graph?._nodes_by_id?.[id] ?? null;
  } catch (_) {
    return null;
  }
}

function nodesOfType() {
  const out = [];
  for (const n of app.graph?._nodes ?? []) {
    if (n?.comfyClass === NODE_NAME || n?.type === NODE_NAME) out.push(n);
  }
  return out;
}

// 执行被中断 / 报错：按 batch.id 精确清理本批剩余（默认开，可用高级开关关掉）
async function autoCleanOnAbort(kind, detail) {
  const flagName = kind === "error" ? "auto_clean_error" : "auto_clean_stop";
  const pid = detail?.prompt_id;
  for (const node of nodesOfType()) {
    const st = node._odWc;
    const info = st?.batch || node.properties?.[BATCH_PROP];
    if (!info?.id) continue;
    if (pid && Array.isArray(info.sent) && info.sent.length && !info.sent.includes(pid)) continue;
    if (!wv(node, flagName, true)) continue;
    try {
      const r = await app.api.fetchApi("/comfy_0DAYE/wildcard/batch/cancel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ batch_id: info.id, action: "remaining", node: node.id }),
      });
      const d = await r.json().catch(() => ({}));
      if (st) {
        st.last = `${kind === "error" ? "出错" : "停止"}：已自动清理剩余 ${d?.removed ?? 0} 条`;
        renderStatus(node);
      }
    } catch (_) {}
  }
}

app.registerExtension({
  name: "0DAYE.TextWildcardPanel",

  setup() {
    // 引擎现场切换（不刷新页面）：切到 Vue → 折叠态收缩；切回旧版 → 撑回全高
    onEngineSwitch((vue) => {
      for (const n of nodesOfType()) {
        try {
          if (n._odWc) applyPanelRootH(n._odWc);
          try { n._odWcTabs?.replay?.(); } catch (_) {}
          if (vue) collapseFit(n);
          else n.expandToFitContent?.();
        } catch (_) {}
      }
    });

    // 执行完成：把后端 ui.report / picked 写进面板状态行
    app.api?.addEventListener?.("executed", (e) => {
      const d = e?.detail;
      if (!d) return;
      const node = nodeOf(d.node ?? d.display_node);
      if (!node || (node.type !== NODE_NAME && node.comfyClass !== NODE_NAME)) return;
      const st = node._odWc;
      if (!st) return;
      const pick = (v) => (Array.isArray(v) ? v[0] : v);
      const report = pick(d.output?.report);
      const picked = pick(d.output?.picked);
      const m = /游标\s*(\d+)/.exec(String(report || ""));
      if (m) st.cursor = Number(m[1]);
      if (picked) st.last = String(picked);
      if (report) st.report = String(report);
      renderStatus(node);
      scheduleCount(node, 300);
    });

    app.api?.addEventListener?.("execution_interrupted", (e) => autoCleanOnAbort("stop", e?.detail));
    app.api?.addEventListener?.("execution_error", (e) => autoCleanOnAbort("error", e?.detail));
  },

  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData.name !== NODE_NAME) return;

    const onNodeCreated = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function () {
      const r = onNodeCreated?.apply(this, arguments);
      autoAssignKey(this);
      attachPanel(this);
      if (!this._odWcTabs) createTabsWidget(this);
      installGestureFlag();
      installTabSizeHooks(this);
      hookWidgets(this);
      applyAdvancedFallback(this);
      try { this._odWcTabs?.init?.(false); } catch (_) {}
      // 新建节点：宽度固定成面板好读的 360，高度按控件自然值（含标签栏与面板）
      try {
        const sz = this.computeSize?.();
        if (sz) this.setSize([Math.max(360, sz[0]), sz[1]]);
      } catch (_) {}
      installCollapseFit(this);
      collapseFit(this);
      this._odWcCreatePending = true;
      setTimeout(() => {
        if (this._odWcCreatePending) {
          this._odWcCreatePending = false;
          collapseFit(this);
        }
      }, 0);
      scheduleRefresh(this);   // 与 configure 的触发合并成一轮（150ms 去抖 + 共享缓存）
      return r;
    };

    // LiteGraph.createNode 构造期 node.id 还是 -1 → 在 onAdded 补一次 key 分配与引擎刷新
    const origOnAdded = nodeType.prototype.onAdded;
    nodeType.prototype.onAdded = function () {
      const ra = origOnAdded?.apply(this, arguments);
      autoAssignKey(this);
      if (this._odWc) applyPanelRootH(this._odWc);
      try { if (!this._odWcTabs) createTabsWidget(this); } catch (_) {}
      installGestureFlag();
      installTabSizeHooks(this);
      try { this._odWcTabs?.syncPanels?.(); } catch (_) {}
      applyAdvancedFallback(this);
      installCollapseFit(this);
      return ra;
    };

    const origConfigure = nodeType.prototype.configure;
    nodeType.prototype.configure = function () {
      this._odWcCreatePending = false;
      const rc = origConfigure?.apply(this, arguments);
      autoAssignKey(this);
      if (this._odWc) {
        this._odWc.h = readStoredPanelH(this);
        applyPanelRootH(this._odWc);
      }
      try { if (!this._odWcTabs) createTabsWidget(this); } catch (_) {}
      installGestureFlag();
      installTabSizeHooks(this);
      applyAdvancedFallback(this);
      installCollapseFit(this);
      hookWidgets(this);
      renderStatus(this);
      // 工作流加载：先按记录的页恢复可见性与该页高度（老工作流没有 odWcTab → 第一页）
      try { this._odWcTabs?.init?.(true); } catch (_) {}
      // configure 后控件值才就位：同步一次清单并统计（与 onNodeCreated 的触发合并去抖）
      scheduleRefresh(this);
      return rc;
    };

    const origRemoved = nodeType.prototype.onRemoved;
    nodeType.prototype.onRemoved = function () {
      try {
        if (this._odWc) {
          clearTimeout(this._odWc.countTimer);
          clearTimeout(this._odWc.refreshTimer);
          this._odWc.countSeq++;
        }
      } catch (_) {}
      return origRemoved?.apply(this, arguments);
    };
  },
});
