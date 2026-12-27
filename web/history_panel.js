// 文本缓存节点历史面板 —— comfy_0DAYE
// 节点体内「历史记录」区域：条数由节点参数 history_max 决定（默认 100，可调 1–1000），
// 面板每屏 100 条分页（上一页/下一页 + 页码/总数），每条 = 序号 + 截断文本 + 加入/复制/回填三按钮；
// 悬停弹出完整文本；执行完成后自动刷新；history_key=-1 时写入当前节点实例 id 实现自动隔离。
// 分页纯展示：不改变条目编号（history_index 仍索引完整历史列表的第 N 条），也不改三个按钮对具体条目的行为。
// 面板高度由底部手柄单独调节（p.h，默认 160px，随工作流持久化在 node.properties.odPanelH）。
// 关键机制（勿改坏）——两套引擎两套布局体系，面板「固定高度」的实现完全不同（详见 attachPanel）：
//   LiteGraph：_arrangeWidgets/distributeSpace 在「有 computeLayoutSize 的 widget」间均分富余高度
//     → 面板钉死 computeLayoutSize min=max=p.h（不参与分配）；
//   Nodes 2.0：widget 由 CSS Grid（lg-node-widgets）渲染，行高只有 auto（hasLayoutSize=true，
//     参与富余高度均分）与 min-content（固定为内容高）两种 → 必须让 computeLayoutSize 呈现为 null
//     （hasLayoutSize=false → min-content 行）+ root 元素写死 flex:none + 像素高
//     （实测：只写 height 会被包装层 *:flex-1 的 flex:1 拉伸覆盖 → 面板锁死、文本框独吞增量）。
//   共同效果：①拖手柄 → 面板 +delta、节点总高同步 +delta → 提示词框分到 0 增量，只有面板变高；
//   ②拖节点右下角 → 面板不动、多余高度全归提示词框（原生行为）。
//   引擎设置切换【不刷新页面】（bundle 实测无 onChange/reload）→ 所有引擎判定必须现查
//   isVueNodes()、禁止按挂载时锁存（computeLayoutSize 用动态 getter 双形态呈现，见 attachPanel③）。
// text / override_text 均走新前端原生渲染：text 为纯连线端口（force_input，无文本框）。
import { app } from "../../../scripts/app.js";
import { isVueNodes, collapseFit, installCollapseFit, onEngineSwitch, installPanelResync } from "./od_engine.js";
import {
  DEFAULT_HISTORY_MAX,
  MAX_HISTORY_MAX,
  ROWS_PER_PAGE,
  BTN_LABELS,
  BTN_TIPS,
  PAGE_LABELS,
  normHistoryMax,
  historyIndexMax,
  emptyHistoryText,
  pageSlice,
  pageLabel,
  appendResultText,
} from "./text_cache_core.js";

const NODE_NAME = "TextCacheWithHistory";
const PANEL_H = 170; // 默认面板高度（px）
const PANEL_MIN = 80; // 面板最小高度（px，拖拽手柄/节点缩放的硬下限）
const PANEL_MAX = 1000; // 面板最大高度（px，拖拽手柄上限）
const DEFAULT_W = 310; // 新建节点默认宽（按用户工作流实测尺寸）
const DEFAULT_H = 470; // 新建节点默认高（含 prefix_switch 开关、历史面板默认 170px）
const ROW_BRIEF_MAX = 120; // 行内展示的截断长度（字符）

const STYLE_ID = "0daye-histpanel-style";
function ensureStyle() {
  if (document.getElementById(STYLE_ID)) return;
  const el = document.createElement("style");
  el.id = STYLE_ID;
  el.textContent = `
    /* Vue(Nodes 2.0)：DOM widget 的包装 div.dom-widget 默认落 subgrid 第一子列(min-content)，
   宽度只由内容决定、节点拉宽时不跟随。:has() 声明式跨满两列，重建包装 div 自动重新匹配。 */
div.dom-widget:has(> .od-hp){grid-column:1 / -1;min-width:0;}
.od-hp{width:100%;height:100%;box-sizing:border-box;display:flex;flex-direction:column;
      background:#16161b;color:#cfcfd6;font-family:Consolas,'Microsoft YaHei',monospace;
      font-size:12px;line-height:1.5;padding:4px 6px;border-top:1px solid #33333c;}
    .od-hp-header{color:#8a8f98;font-size:11px;margin-bottom:3px;flex:none;
      display:flex;align-items:center;gap:6px;}
    .od-hp-title{flex:1 1 auto;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
    .od-hp-clear{flex:none;border:1px solid #4a4a55;background:#26262d;color:#cfcfd6;
      border-radius:3px;padding:0 5px;font-size:11px;cursor:pointer;height:18px;line-height:16px;}
    .od-hp-clear:hover{border-color:#a06060;background:#3a2a2c;color:#f0d0d0;}
    .od-hp-list{flex:1 1 auto;min-height:0;overflow-y:auto;}
    .od-hp-empty{color:#6b7280;font-size:11px;padding:6px 2px;}
    .od-hp-row{display:flex;align-items:center;gap:5px;padding:1px 2px;border-radius:3px;}
    .od-hp-row:hover{background:#2a2a31;}
    .od-hp-num{color:#8a8f98;min-width:26px;text-align:right;flex:none;font-size:11px;}
    .od-hp-txt{flex:1 1 auto;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:default;}
    .od-hp-btn{flex:none;border:1px solid #4a4a55;background:#26262d;color:#cfcfd6;
      border-radius:3px;padding:0 5px;font-size:11px;cursor:pointer;height:18px;line-height:16px;}
    .od-hp-btn:hover{border-color:#7a7a88;background:#33333c;}
    .od-hp-btn:disabled{opacity:.45;cursor:default;}
    .od-hp-pager{flex:none;display:none;align-items:center;justify-content:center;gap:6px;
      padding:1px 0 0;}
    .od-hp-pageinfo{color:#8a8f98;font-size:11px;min-width:110px;text-align:center;}
    .od-hp-tip{position:fixed;z-index:9999;max-width:520px;white-space:pre-wrap;word-break:break-word;
      background:#0f0f13;border:1px solid #55555f;color:#e6e6ee;font-size:12px;line-height:1.5;
      padding:6px 8px;border-radius:4px;box-shadow:0 2px 10px rgba(0,0,0,.5);pointer-events:none;}
    .od-hp-grip{flex:none;height:8px;cursor:ns-resize;margin:2px -6px -4px;
      background:linear-gradient(to bottom,transparent 2px,#3a3a44 2px,#3a3a44 3px,transparent 3px,
        transparent 5px,#3a3a44 5px,#3a3a44 6px,transparent 6px);}
    .od-hp-grip:hover{background-color:#2a2a31;}
  `;
  document.head.appendChild(el);
}

// —— 面板高度状态：p.h（节点单位），持久化到 node.properties.odPanelH（随工作流保存）——
function clampPanelH(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return PANEL_H;
  return Math.max(PANEL_MIN, Math.min(PANEL_MAX, n));
}
function readStoredPanelH(node) {
  return clampPanelH(node?.properties?.odPanelH);
}
function persistPanelH(node, h) {
  try {
    node.properties = node.properties || {};
    node.properties.odPanelH = h;
  } catch (_) {}
}

// —— 面板 root 高度：Vue 模式写死像素高，LiteGraph 模式走 height:100% 由布局层分配 ——
// Vue 的 CSS Grid 体系不消费 computeLayoutSize 数值（只看函数是否存在），
// min-content 行高 = root 元素实际高，必须在这里写死；p.h 变化时（拖手柄/configure 恢复）都要重调。
// 注意（实测踩坑）：Vue 包装层类名 *:flex-1 会给 root 加 flex:1 → 内联 height 被 flex 拉伸覆盖、
// min-content 行也算不到指定高度（表现为面板锁死、增量全被文本框吃掉）→ 必须 flex:none 让 height 生效。
// 引擎必须【每次调用现查】不能锁存：切换引擎设置不刷新页面（实测 bundle 确认 onChange 无 reload），
// 同一批节点实例会在两套引擎间往返，锁存值切引擎后必然过期。
function applyPanelRootH(p) {
  if (isVueNodes()) {
    p.root.style.flex = "none";
    p.root.style.height = `${p.h}px`;
  } else {
    p.root.style.flex = ""; // 清掉可能残留的 Vue 模式内联 flex，交给旧版布局层
    p.root.style.height = "100%";
  }
}

// —— history_key=-1（自动）时写入当前节点实例编号 ——
// 让前端永远读不到 stale 的 widget.width：前端公式 = (widget.width ?? node.width) - margin*2，
// `widget.width` 有值就压过 node.width（实测残留 362 vs node 310）。装成只读 getter 现查 node.size[0]，
// 谁 set 都无效 —— 不写任何 CSS，不会影响其它布局。
function lockWidgetWidth(w) {
  if (!w || w._odWidthLocked) return;
  try {
    Object.defineProperty(w, "width", {
      configurable: true,
      get() {
        const nw = Math.round(Number(this.node?.size?.[0])) || 0; // size 是 Proxy(Float64Array)，不能用 Array.isArray
        return nw;
      },
      set() {},
    });
    w._odWidthLocked = true;
  } catch (_) {
    console.warn("[0DAYE] lockWidgetWidth 失败:", _);
  }
}

// 把 root 的宽度钉成「节点宽 - 20」像素（两侧各 10 由包装层 margin 提供）。
// root 与包装层共享同一 transform，所以这里的 px 与画布单位同尺度；值有上界 = 节点宽，
// 绝不会像「清空宽度交给 CSS」那样被上层容器（实测 isolate 1537px）撑满。
function pinRootW(node, p) {
  if (!p?.root || !node) return;
  const nw = Math.round(Number(node.size?.[0])) || 0;
  if (nw < 80) return;
  const want = `${nw - 20}px`;
  if (p.root.style.width !== want) p.root.style.width = want;
}

function autoAssignKey(node) {
  const kw = node.widgets?.find((w) => w.name === "history_key");
  if (kw && (kw.value === -1 || kw.value === "-1")) kw.value = node.id;
}

// —— 面板构建 ——
function makePanel() {
  ensureStyle();
  const root = document.createElement("div");
  root.className = "od-hp";
  const header = document.createElement("div");
  header.className = "od-hp-header";
  const title = document.createElement("span");
  title.className = "od-hp-title";
  title.textContent = "历史记录";
  // 标题栏三个清空按钮（名称按节点上文本框的实际位置：上框=prefix、下框=override_text）：
  // 清空上/下框 = 纯显示层便利按钮，等价手动 Ctrl+A→Delete，只写 widget 值、不碰后端执行逻辑；
  // 清空历史 = 调后端 API 清当前节点抽屉（内存+持久化文件同步）。
  const mkClear = (label, tip) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "od-hp-clear";
    b.textContent = label;
    b.title = tip;
    return b;
  };
  const clearTopBtn = mkClear("清空上框", "一键清空 prefix 触发词前缀框");
  const clearBottomBtn = mkClear("清空下框", "一键清空 override_text（恢复 text 直通 / 静音走历史）");
  const clearHistBtn = mkClear("清空历史", "清空本节点的历史记录（含持久化文件，不可恢复）");
  header.appendChild(title);
  header.appendChild(clearTopBtn);
  header.appendChild(clearBottomBtn);
  header.appendChild(clearHistBtn);
  const list = document.createElement("div");
  list.className = "od-hp-list";
  // 分页条（每屏 ROWS_PER_PAGE 条）：上限 1000 时 DOM 只渲染 100 行，滚动不会变钝
  const pager = document.createElement("div");
  pager.className = "od-hp-pager";
  const btnPrev = makeBtn(PAGE_LABELS.prev);
  btnPrev.title = `查看更新的一屏（每屏最多 ${ROWS_PER_PAGE} 条）`;
  const pageInfo = document.createElement("span");
  pageInfo.className = "od-hp-pageinfo";
  const btnNext = makeBtn(PAGE_LABELS.next);
  btnNext.title = `查看更早的一屏（每屏最多 ${ROWS_PER_PAGE} 条）`;
  pager.appendChild(btnPrev);
  pager.appendChild(pageInfo);
  pager.appendChild(btnNext);
  const grip = document.createElement("div");
  grip.className = "od-hp-grip";
  grip.title = "拖拽调整面板高度";
  root.appendChild(header);
  root.appendChild(list);
  root.appendChild(pager);
  root.appendChild(grip);
  const tip = document.createElement("div");
  tip.className = "od-hp-tip";
  tip.style.display = "none";
  document.body.appendChild(tip);
  return {
    root, list, grip, tip, pager, btnPrev, btnNext, pageInfo,
    clearTopBtn, clearBottomBtn, clearHistBtn,
    entries: [], page: 0, renderedPage: 0,
  };
}

// —— 面板底部手柄：单独拖拽调整面板高度 ——
// 做法：面板 +delta 的同时把节点总高 +delta → 提示词框分配额不变，只有面板变高。
// 坐标换算：clientY 增量是屏幕像素，node.size / p.h 是画布（节点）单位，需除以画布缩放。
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
    applyPanelRootH(p); // 引擎可能已被现场切换（不刷新页面），拖前刷新 root 样式并清残留
    try { p.grip.setPointerCapture(ev.pointerId); } catch (_) {}
  });
  p.grip.addEventListener("pointermove", (ev) => {
    if (!dragging) return;
    ev.stopPropagation();
    const scale = app.canvas?.ds?.scale || 1;
    // 取整：避免小数高度在连续 move 事件中累积漂移（节点高度与面板 min 的差值会被弹性控件吃掉）
    const want = Math.round(clampPanelH(startH + (ev.clientY - startY) / scale));
    const delta = want - p.h;
    if (Math.abs(delta) < 0.5) return;
    p.h = want;
    persistPanelH(node, want);
    applyPanelRootH(p); // Vue 模式同步 root 像素高（LiteGraph 由 computeLayoutSize 钉死，无需处理）
    node.setSize([node.size[0], node.size[1] + delta]); // 总高同步 +delta，上方控件不受影响
    node.setDirtyCanvas?.(true, true);
  });
  const end = () => { dragging = false; };
  p.grip.addEventListener("pointerup", end);
  p.grip.addEventListener("pointercancel", end);
}

function attachPanel(node) {
  if (node._odHp) {
    // 已挂载过（重复调用/热重载）：补一次宽度锁定与像素宽，别直接返回
    lockWidgetWidth(node._odHp.widget);
    pinRootW(node, node._odHp);
    return;
  }
  const p = makePanel();
  node._odHp = p; // 状态与渲染共用同一对象（高度状态 p.h 必须与闭包引用一致）
  p.h = readStoredPanelH(node);
  const widget = node.addDOMWidget("0daye_histpanel", "histpanel", p.root, {
    serialize: false,
    hideOnZoom: false,
    getMinHeight: () => PANEL_MIN,
  });
  // 双引擎面板高度策略（两套布局体系，机制完全不同，勿混用，见文件头注释）：
  // ① LiteGraph：_arrangeWidgets → distributeSpace 把节点富余高度在「有 computeLayoutSize 的
  //    widget」间按 (minSize, maxSize 缺省 ∞) 均分。面板必须钉死 min=max=p.h（remaining=0 不参与
  //    分配）→ 拖手柄时节点 +delta 恰被面板 min 增量吃掉，文本框分配额不变。
  //    勿回退为「探测 override_text 是否弹性再决定钉/不钉」的旧写法（textWidgetIsFlexible 已删）：
  //    override_text 转输入端口后无 computeLayoutSize，探测必然失败 → 面板 maxSize=∞ → 均分回归。
  // ② Nodes 2.0（实测踩坑，2026-10-17）：widget 由 CSS Grid 渲染，与 distributeSpace 完全脱钩——
  //    行高判定 = (shouldExpand(类型白名单) || hasLayoutSize) ? auto : min-content，其中
  //    hasLayoutSize = typeof computeLayoutSize === "function"（只看函数存在与否，数值不被消费；
  //    实测钉死 min=max 时 p.h 涨 358 而面板 DOM 只涨 100，均分照旧）。正解：让该属性呈现为 null
  //    → hasLayoutSize=false → 面板行变 min-content（= root 写死的像素高），拖手柄时节点 +delta
  //    恰被这一行吃掉 → auto 行（prefix/override_text）分到 0 增量，输入框不再跟着拉伸。
  // ③ 引擎可【不刷新页面】随时切换（设置项无 onChange/reload，实测 bundle 确认），同一批节点
  //    实例会往返两套引擎 → 此属性绝不能按挂载时的引擎锁存。用 getter 动态呈现：
  //    Vue 布局每次渲染 typeof 检查拿到 null（min-content），LiteGraph 每次 arrange 拿到钉死
  //    函数（消费数值），两边各自在布局时现查 isVueNodes()，天然随引擎切换自愈。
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
    set() {}, // 本插件独占该 widget 实例，吞掉外部赋值，保证引擎分支不被覆盖
  });
  // 反向配套：Vue 下面板 computeLayoutSize 呈现为 null，node.computeSize()（折叠收缩的尺寸
  // 来源）会把它按 26px 兜底而不是实际 p.h → 收缩会裁掉面板。给 computeSize 也做双形态：
  // Vue 下返回 [w, p.h]（computeSize 循环 t += p.h，与旧版经 computeLayoutSize 的 min 同值），
  // 旧版下不存在（走 computeLayoutSize 分支，现有布局逻辑原样）。
  // 安全性：仅覆写自有面板 widget（勿碰其它 widget 的该回调是既定教训），返回值只依赖 p.h
  // 常量态，且该回调仅被 node.computeSize() 消费，不影响 Vue 的 CSS Grid 行高（那套只看
  // computeLayoutSize 是否为函数）。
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
  // —— 修「面板比节点宽/窄」（2026-11-17 实测 #380：widgetW=362 vs nodeW=310）——
  // 前端覆盖层每帧算 wrapperW = (widget.width ?? node.width) - margin*2；`widget.width` 有值就压过
  // node.width，而它是**残留旧值**（节点被缩过，字段没跟着更新）→ 包装层永远按旧宽画。
  // 这里只同步这个字段（不写任何 CSS，不会再出现面板被拉满画布那种副作用），
  // 并在属性面板开关 / 选中变化 / 画布 resize 后重推一次。
  const syncPanelWidth = () => {
    const pp = node._odHp;
    if (!pp?.widget) return;
    const nw = Math.round(Number(node.size?.[0])) || 0;
    if (nw >= 80 && pp.widget.width !== nw) pp.widget.width = nw;
  };
  // 更彻底：把 widget.width 变成只读 getter（现查 node.size[0]），前端每帧读到的都是当前宽。
  // 兜底且决定性的一招：**直接写 root 的像素宽**（= 节点宽 - 20，两侧留白由包装层 margin 提供）。
  // 前端每帧会重写包装层（实测 #354 nodeW=756 而包装层按 352 算 → 只占 1/3 宽），但 root 的内联
  // 样式前端不碰；值有界，不会像清空宽度那样被父容器撑满（上次横贯画布就是这么来的）。
  pinRootW(node, p);
  lockWidgetWidth(widget);
  syncPanelWidth();
  const reflow = () => {
    syncPanelWidth();
    pinRootW(node, p);
  };
  installPanelResync(node, reflow);
  // 拖节点缩放时也要同步（旧版前端不保证把 widget.width 更新到新尺寸）
  if (!node._odHpWidthHook) {
    node._odHpWidthHook = true;
    const prevResize = node.onResize;
    node.onResize = function () {
      const r = prevResize?.apply(this, arguments);
      try { reflow(); } catch (_) {}
      return r;
    };
  }
  attachResizeGrip(node, p);
  p.clearTopBtn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    clearBox(node, p.clearTopBtn, "prefix");
  });
  p.clearBottomBtn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    clearBox(node, p.clearBottomBtn, "override_text");
  });
  p.clearHistBtn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    clearHistory(node, p.clearHistBtn);
  });
  p.btnPrev.addEventListener("click", (ev) => {
    ev.stopPropagation();
    setPage(node, p.page - 1);
  });
  p.btnNext.addEventListener("click", (ev) => {
    ev.stopPropagation();
    setPage(node, p.page + 1);
  });

  hookHistoryMax(node); // history_max 改动后即时收紧 history_index 上限与空态文案
  updatePanel(node, []);
  applyHistoryMaxBound(node);
  refreshHistory(node); // 持久化历史：新建/加载后直接恢复显示（无需先执行一次）
}

// —— 渲染 ——
// entries 是完整历史（后端编号原样保留），只渲染当前页；翻页不重新请求后端、不改任何条目值。
function updatePanel(node, entries) {
  const p = node._odHp;
  if (!p) return;
  p.entries = Array.isArray(entries) ? entries : [];
  const view = pageSlice(p.entries, p.page, ROWS_PER_PAGE);
  const pageChanged = view.page !== p.renderedPage;
  p.page = view.page;
  p.renderedPage = view.page;
  p.list.textContent = "";
  if (!view.total) {
    const e = document.createElement("div");
    e.className = "od-hp-empty";
    e.textContent = emptyHistoryText(historyMaxOf(node));
    p.list.appendChild(e);
    p.pager.style.display = "none";
    return;
  }
  if (pageChanged) p.list.scrollTop = 0;
  for (const ent of view.items) {
    const row = document.createElement("div");
    row.className = "od-hp-row";

    const num = document.createElement("span");
    num.className = "od-hp-num";
    num.textContent = `#${ent.index}`; // 后端完整历史里的编号，分页不改变它

    const txt = document.createElement("span");
    txt.className = "od-hp-txt";
    txt.textContent = brief(ent.text, ROW_BRIEF_MAX);

    // 「加入」放在「复制」前面：把该条追加到节点参数指定的 txt（追加不覆盖、已存在跳过）
    const btnA = makeBtn(BTN_LABELS.append);
    btnA.title = BTN_TIPS.append;
    btnA.addEventListener("click", (ev) => {
      ev.stopPropagation();
      appendEntry(node, ent.text, btnA);
    });
    const btnC = makeBtn(BTN_LABELS.copy);
    btnC.title = BTN_TIPS.copy;
    btnC.addEventListener("click", (ev) => {
      ev.stopPropagation();
      copyText(ent.text, btnC);
    });
    const btnF = makeBtn(BTN_LABELS.fill);
    btnF.title = BTN_TIPS.fill;
    btnF.addEventListener("click", (ev) => {
      ev.stopPropagation();
      fillManual(node, ent.text, btnF);
    });

    row.appendChild(num);
    row.appendChild(txt);
    row.appendChild(btnA);
    row.appendChild(btnC);
    row.appendChild(btnF);

    // 自定义悬浮弹层（完整文本）
    row.addEventListener("mouseenter", (ev) => showTip(p, ent.text, ev));
    row.addEventListener("mousemove", (ev) => moveTip(p, ev));
    row.addEventListener("mouseleave", () => hideTip(p));

    p.list.appendChild(row);
  }
  // 分页条：页码 + 总页数 + 总条数（条目少于一屏时按钮不可点，信息仍显示）
  p.pageInfo.textContent = pageLabel(view.page, view.pages, view.total);
  p.btnPrev.disabled = view.page <= 0;
  p.btnNext.disabled = view.page >= view.pages - 1;
  p.pager.style.display = "flex";
}

// 翻页：仅重渲染当前页（entries 已在内存里，不触发后端请求）
function setPage(node, page) {
  const p = node._odHp;
  if (!p) return;
  const view = pageSlice(p.entries || [], page, ROWS_PER_PAGE);
  if (view.page === p.page) return;
  p.page = view.page;
  updatePanel(node, p.entries);
}

// 本节点历史上限（后端 history_max，默认 100，可调 1–1000）
function historyMaxOf(node) {
  const w = node.widgets?.find((x) => x.name === "history_max");
  return normHistoryMax(w ? w.value : DEFAULT_HISTORY_MAX);
}

// history_index 的动态上限：跟随 history_max（history_max 调小后旧值一并被钳到上限内）。
// 静态 schema 只能给 MAX_HISTORY_MAX-1（定义期拿不到工作流控件值），这里补上真正的动态上限。
function applyHistoryMaxBound(node) {
  const cap = historyMaxOf(node);
  const hw = node.widgets?.find((x) => x.name === "history_max");
  if (hw) {
    hw.options = hw.options || {};
    if (hw.options.min !== 1) hw.options.min = 1;
    if (hw.options.max !== MAX_HISTORY_MAX) hw.options.max = MAX_HISTORY_MAX;
  }
  const iw = node.widgets?.find((x) => x.name === "history_index");
  if (iw) {
    const want = historyIndexMax(cap);
    iw.options = iw.options || {};
    if (iw.options.min !== 0) iw.options.min = 0;
    if (iw.options.max !== want) iw.options.max = want;
    const val = Number(iw.value);
    const fixed = Number.isFinite(val) ? Math.max(0, Math.min(want, val)) : 0;
    if (Number(iw.value) !== fixed) {
      iw.value = fixed;
      if (typeof iw.callback === "function") {
        try { iw.callback(fixed); } catch (_) {}
      }
      try { node.setDirtyCanvas?.(true, true); } catch (_) {}
    }
  }
  // 空面板文案里的「最多 N 条」跟随 history_max（有内容时不动列表，避免打断操作）
  const p = node._odHp;
  if (p && !(p.entries && p.entries.length)) updatePanel(node, []);
}

// history_max 控件改动 → 立即重算 history_index 上限。包装原 callback（可链式，幂等）
function hookHistoryMax(node) {
  const hw = node.widgets?.find((w) => w.name === "history_max");
  if (!hw || hw._odTcMaxHooked) return;
  hw._odTcMaxHooked = true;
  const prev = hw.callback;
  hw.callback = function () {
    const r = typeof prev === "function" ? prev.apply(this, arguments) : undefined;
    try { applyHistoryMaxBound(node); } catch (_) {}
    return r;
  };
}

function brief(s, n) {
  const flat = String(s).replace(/\s+/g, " ");
  return flat.length > n ? flat.slice(0, n) + "…" : flat;
}

function makeBtn(label) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "od-hp-btn";
  b.textContent = label;
  return b;
}

function flash(btn, text, tip) {
  const oldText = btn.textContent;
  const oldTip = btn.title;
  btn.textContent = text;
  if (tip) btn.title = tip;
  setTimeout(() => {
    btn.textContent = oldText;
    if (tip) btn.title = oldTip;
  }, 900);
}

async function copyText(txt, btn) {
  try {
    await navigator.clipboard.writeText(txt);
  } catch (_) {
    const ta = document.createElement("textarea");
    ta.value = txt;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
    } catch (_) {}
    document.body.removeChild(ta);
  }
  flash(btn, "已复制");
}

// 「加入」：把该条历史文本追加到节点参数 append_txt_path 指定的 txt。
// 后端负责路径解析（绝对/相对 output/%ENV%）、自动建文件、按行去重（忽略首尾空白）、
// 追加不覆盖与各类错误；前端只负责取路径、发请求、按返回状态给明确提示（错误一律弹窗，不静默失败）。
async function appendEntry(node, text, btn) {
  const pw = node.widgets?.find((w) => w.name === "append_txt_path");
  const path = pw ? String(pw.value ?? "").trim() : "";
  if (!path) {
    const ui = appendResultText(
      "error",
      "未填写路径：请先在节点参数「加入文件路径」中填写要追加的 txt 文件",
    );
    flash(btn, "请先填路径", ui.detail);
    window.alert(ui.text);
    return;
  }
  let resp = null;
  btn.disabled = true;
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/text_cache/append", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, text }),
    });
    const d = await r.json().catch(() => null);
    resp = d && d.status
      ? d
      : { status: "error", message: `后端返回异常（HTTP ${r.status}），请确认插件版本已重启生效` };
  } catch (e) {
    resp = { status: "error", message: `无法连接后端：${e?.message || e}` };
  } finally {
    btn.disabled = false;
  }
  const ui = appendResultText(resp.status, resp.message);
  flash(btn, ui.text, ui.detail);
  if (ui.mode === "alert") window.alert(ui.text);
}

// 回填：写入 override_text，并确保 mode=自动（自动下 override_text 优先级最高，输出即生效）
function fillManual(node, txt, btn) {
  const mw = node.widgets?.find((w) => w.name === "override_text");
  const md = node.widgets?.find((w) => w.name === "mode");
  if (mw) {
    mw.value = txt;
    if (typeof mw.callback === "function") {
      try { mw.callback(txt); } catch (_) {}
    }
  }
  if (md && md.value !== "自动") {
    md.value = "自动";
    if (typeof md.callback === "function") {
      try { md.callback("自动"); } catch (_) {}
    }
  }
  try { node.setDirtyCanvas(true, true); } catch (_) {}
  flash(btn, "已回填");
}

// 一键清空指定多行文本框（prefix / override_text）：与手动 Ctrl+A→Delete 结果完全相同
//（仅写 widget 值，不碰执行逻辑）。若该 widget 已被拖成连线端口且接了线，
// 运行值来自连线、清空文本框无意义，提示用户删线。
function clearBox(node, btn, widgetName) {
  const linked = node.inputs?.some((i) => i.name === widgetName && i.link != null);
  if (linked) {
    flash(btn, "请先删线");
    return;
  }
  const w = node.widgets?.find((x) => x.name === widgetName);
  if (w) {
    w.value = "";
    if (typeof w.callback === "function") {
      try { w.callback(""); } catch (_) {}
    }
  }
  try { node.setDirtyCanvas(true, true); } catch (_) {}
  flash(btn, "已清空");
}

// 清空历史：调后端 API 清当前节点抽屉（内存 + 持久化文件同步），成功后清空面板显示。
// 后端 execute 是类方法拿不到实例，清空只能走 HTTP 路由；JS 失败时历史仍在、不影响执行。
async function clearHistory(node, btn) {
  const kw = node.widgets?.find((w) => w.name === "history_key");
  const key = kw ? Number(kw.value) : -1;
  if (!window.confirm(`确定清空本节点的历史记录吗？（history_key=${key}，不可恢复）`)) return;
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/text_cache/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }),
    });
    if (!r.ok) throw new Error(String(r.status));
    updatePanel(node, []);
    flash(btn, "已清空");
  } catch (_) {
    flash(btn, "清空失败");
  }
}

// 拉取本节点抽屉的持久化历史并刷新面板：重启/加载工作流后无需执行即可恢复显示。
// 失败静默（后端旧版本无此路由时退回空面板，执行后由 executed 事件正常刷新）。
async function refreshHistory(node) {
  const kw = node.widgets?.find((w) => w.name === "history_key");
  const key = kw ? Number(kw.value) : -1;
  try {
    const r = await app.api.fetchApi(`/comfy_0DAYE/text_cache/list?key=${encodeURIComponent(key)}`);
    if (!r.ok) return;
    const d = await r.json();
    if (typeof d?.history_list === "string") updatePanel(node, parseList(d.history_list));
  } catch (_) {}
}

// —— 悬浮弹层 ——
function showTip(p, text, ev) {
  p.tip.textContent = text;
  p.tip.style.display = "block";
  moveTip(p, ev);
}
function moveTip(p, ev) {
  const pad = 12;
  let x = ev.clientX + pad;
  let y = ev.clientY + pad;
  const r = p.tip.getBoundingClientRect();
  if (x + r.width > window.innerWidth - 8) x = Math.max(8, ev.clientX - r.width - pad);
  if (y + r.height > window.innerHeight - 8) y = Math.max(8, ev.clientY - r.height - pad);
  p.tip.style.left = `${x}px`;
  p.tip.style.top = `${y}px`;
}
function hideTip(p) {
  p.tip.style.display = "none";
}

// —— 解析后端 history_list（行格式：`N. 文本`，换行已用 ⏎ 占位）——
function parseList(str) {
  const out = [];
  const lines = String(str || "").split("\n");
  for (const line of lines) {
    const m = /^\s*(\d+)\.\s?(.*)$/.exec(line);
    if (m) {
      out.push({ index: parseInt(m[1], 10), text: m[2].replace(/⏎/g, "\n") });
    }
  }
  return out;
}

// 执行完成后自动刷新本节点面板
app.api?.addEventListener?.("executed", (e) => {
  const d = e?.detail;
  if (!d || !app.graph) return;
  const nodeId = d.node ?? d.display_node;
  if (nodeId == null) return;
  let node = null;
  try {
    node = app.graph.getNodeById ? app.graph.getNodeById(nodeId) : app.graph._nodes_by_id?.[nodeId];
  } catch (_) {}
  if (!node || node.type !== NODE_NAME) return;
  // 后端 executed 的 output 值为「数组」（如 {"history_list": ["..."]}），取首元素
  const raw = d.output?.history_list;
  const s = Array.isArray(raw) ? raw[0] : raw;
  if (typeof s === "string") updatePanel(node, parseList(s));
  // 「用过即置顶」后编号会漂移（原 index=4 那条已到 0 号位）：后端仅在本次主体取自历史
  // （自动回退 / 显式历史模式）时回传 history_index=[0]，这里把控件同步归零，
  // 使下一轮仍指向同一条文本。上游/回填路径不带该键，控件保持用户原值。
  const hi = d.output?.history_index;
  const hiVal = Array.isArray(hi) ? hi[0] : hi;
  if (typeof hiVal === "number") syncHistoryIndex(node, hiVal);
});

// 把 history_index 控件同步为指定值（仅在值不同时写，避免无谓重绘）
function syncHistoryIndex(node, val) {
  const w = node.widgets?.find((x) => x.name === "history_index");
  if (!w || Number(w.value) === val) return;
  w.value = val;
  if (typeof w.callback === "function") {
    try { w.callback(val); } catch (_) {}
  }
  try { node.setDirtyCanvas(true, true); } catch (_) {}
}

// —— V1 config 的 advanced 折叠标记兜底（实测踩坑，勿删）——
// 后端 text_cache.py 已给 4 个控件声明 advanced=True（/object_info 里也确实携带），
// 但新前端（1.55.x）把 V1 nodeData 转成内部 V2 规格时对本节点会丢失该标记
// （实测 SI 同构 config 落到 widget.options.advanced=true，TC 却变 false，根因在前端转换层）。
// 因此这里按后端定义硬编码补写：options.advanced（对齐正常路径）+ _visibility.surfaces
// （可见性判定实际消费的即时状态；仅改 options 不重算可见性，实测无效）。
// surfaces 三面的消费方不同（bundle 实挖，勿乱改）：
//   vueNode = Vue 节点画布折叠（isWidgetVisible / processWidget 消费）→ 写 'advanced'；
//   panel   = Vue 设置面板 → 写 'advanced' 保持一致；
//   canvas  = 旧版画布命中测试（getWidgetOnPos → node.isWidgetVisible 消费）→ 必须保持
//             'shown'！若也写 'advanced'，旧版（showAdvanced 恒 false）这 4 个控件会
//             「画得出但点不动」（绘制不走可见性判定，命中测试走）。
// deriveWidgetSurfaces 的 canvas 面只读顶层 w.advanced（不读 options.advanced），
// 故不动 _visibility.surfaces.canvas 时旧版天然平铺可点，与「LiteGraph 全平铺零副作用」一致。
// 与后端 advanced=True 清单保持一致：mode、history_key、history_index、history_max
// （append_txt_path 保持常显：面板「加入」按钮要随时能改目标文件）。
const ADV_WIDGETS = ["mode", "history_key", "history_index", "history_max"];
function applyAdvancedFallback(node) {
  for (const nm of ADV_WIDGETS) {
    const w = node.widgets?.find((x) => x.name === nm);
    if (!w) continue;
    if (w.options) w.options.advanced = true;
    const vis = w._visibility ?? w.visibility;
    if (vis?.surfaces) {
      vis.surfaces.canvas = "shown";
      vis.surfaces.vueNode = "advanced";
      vis.surfaces.panel = "advanced";
    }
  }
}

// prefix 文本框常显（不再随 prefix_switch 收起）：
// 旧实现写 prefixWidget.hidden 收起该行，但 prefix 是多行 STRING → 前端 1.59 走 DOM textarea
// （addMultilineWidget），widget.value 由 readDomWidgetValue(options.getValue) 从元素读取；
// 反复切换 hidden 会导致元素卸载重建、取值指针停留在旧元素，排队时提交的 prefix 变成空串
// （界面有字、工作流 json 有字、prompt 里却是 ""）。常显后元素只挂载一次，取值恒正确。
// prefix_switch 只保留后端语义：关闭时前缀不参与拼接（text_cache.py），框内文本永不清空。

// —— Vue 连线端点校正（2026-10-23 两次失败后重写，勿删）——
// 现象：prefix / override_text 接线后，连线端点偏离端口圆点（prefix 偏上 ~14px、override 偏下 ~12px），
//   固定不动，重启 ComfyUI 后依旧。
// 根因（bundle 反编译 + 控制台实测）：
//   1. 连线端点两级取值——①LayoutStore.slotOffsets 官方实测快照（本节点始终缺快照）；
//      ②算术兜底 getWidgetSlotY 读 input.pos（优先）/ widget.y + 10。
//   2. input.pos 会被 LGraphNode._arrangeWidgetInputSlots() 在 arrange() 里**强制覆盖**成
//      widget.y + NODE_SLOT_HEIGHT*0.5 —— 旧版 LiteGraph 布局模型值。
//   3. 旧版模型的 widget.y 与 Vue CSS Grid DOM 的真实行布局结构性错位：
//      旧模型按 prefix 整行可见 50px 算 y，但 Vue DOM 在 prefix_switch 开启时 prefix 也是 50px（一致）、
//      关闭时 prefix hidden 整行被丢弃 → 两者永远不同步。更糟的是 mode/history_key/history_index
//      在 Vue 折叠态下 DOM 不渲染（不在 slotOffsets 里），但旧模型 widget.y 照样递增 → 差 34~64px。
//      我们自己写 pos 后调用 setDirtyCanvas → 触发 arrange → 立即被覆盖 → 白写。
//   4. 纯端口 text/trigger_text 无 widget，isWidgetInputSlot 为 false → 不走 _arrangeWidgetInputSlots
//      → pos 不会被覆盖，所以它们恰好对得上。
// 修法（纯显示层，三层齐下）：
//   A. installPosSync 里覆写 node._arrangeWidgetInputSlots：Vue 模式下直接 return（旧版布局模型
//      的 widget.y 在 CSS Grid 体系里没有任何发言权，跑起来只会污染 pos）。旧版引擎走原逻辑。
//   B. syncWidgetInputPos 按官方 syncSlotOffsets 同款公式实测 DOM [data-slot-key] 圆点，写
//      input.pos（现在没人覆盖它了）。标题高不硬编码：text(0) 纯端口的内容 y 前端恒按
//      (0+0.7)*NODE_SLOT_HEIGHT=14 渲染/兜底 → 用它反推最稳。
//   C. 去掉 syncWidgetInputPos 里的 setDirtyCanvas —— 它是触发 overwrite 循环的源头。
//      后续需要连线层重绘时 MutationObserver 会自然触发（接线/折叠/展开都会改 DOM）。
// 触发：MutationObserver（childList+subtree，监听 DOM 行结构变化）+ onNodeCreated/onAdded/configure
// 三时机。rAF 去抖，重测仅 ~10 次 rect。
const VUE_TITLE_FALLBACK = 30; // Z.NODE_TITLE_HEIGHT 兜底（仅 text 端口不在 DOM 时用到）
function syncWidgetInputPos(node) {
  if (!isVueNodes() || !node.inputs?.length) return;
  const el = document.querySelector(`[data-node-id="${String(node.id)}"]`);
  if (!el) return;
  const nr = el.getBoundingClientRect();
  const scale = nr.width / el.offsetWidth;
  if (!(scale > 0)) return;
  const yRel = new Map(); // 输入序号 → 圆点中心相对节点元素顶部（含标题）的 y
  for (const s of el.querySelectorAll("[data-slot-key]")) {
    const m = new RegExp(`^${String(node.id)}-in-(\\d+)$`).exec(s.dataset.slotKey || "");
    if (!m) continue;
    const r = s.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    yRel.set(Number(m[1]), (r.top + r.height / 2 - nr.top) / scale);
  }
  if (!yRel.size) return;
  const y0 = yRel.get(0);
  const titleH = y0 != null ? y0 - 14 : VUE_TITLE_FALLBACK;
  node.inputs.forEach((inp, ix) => {
    const y = yRel.get(ix);
    if (y == null) return; // 高级折叠等未渲染的端口跳过（展开时 observer 会再触发）
    inp.pos = [0, Math.round((y - titleH) * 10) / 10]; // 直接写；_arrangeWidgetInputSlots 已被覆写为 no-op
  });
}
function schedulePosSync(node) {
  if (!isVueNodes()) return;
  cancelAnimationFrame(node._odPosRaf);
  node._odPosRaf = requestAnimationFrame(() => {
    node._odPosRaf = 0;
    syncWidgetInputPos(node);
  });
}
function installPosSync(node) {
  // 关键：覆写 _arrangeWidgetInputSlots（LGraphNode 原型方法，arrange() 内调用）。
  //   旧版 Vue 模式下这个函数会强制覆盖所有 widget-linked input 的 pos 为 widget.y + 10
  //   （旧模型值），与 CSS Grid DOM 真实位置结构性错位 → 我们写的 pos 被立即覆盖。
  //   Vue 模式下旧版布局模型没有任何发言权，直接 no-op。旧版引擎走原逻辑。
  if (!node._odOrigArrangeWidgetSlots && typeof node._arrangeWidgetInputSlots === "function") {
    node._odOrigArrangeWidgetSlots = node._arrangeWidgetInputSlots.bind(node);
  }
  node._arrangeWidgetInputSlots = function () {
    if (!isVueNodes()) return this._odOrigArrangeWidgetSlots?.();
    return; // Vue 模式下旧版布局模型的 widget.y 不代表真实行位置，跳过
  };
  if (node._odPosObs) {
    schedulePosSync(node);
    return;
  }
  schedulePosSync(node);
  let tries = 0;
  const tryAttach = () => { // Vue 挂载晚于 onAdded，元素未出现时短暂重试（上限 ~6s 自止）
    if (node._odPosObs) return;
    const el = document.querySelector(`[data-node-id="${String(node.id)}"]`);
    if (!el) {
      if (++tries < 60) setTimeout(tryAttach, 100);
      return;
    }
    // 行结构变化（接线换行 / 开关折叠 / 高级展开）→ 下一帧重测；rAF 去抖，重测仅 ~10 次 rect
    node._odPosObs = new MutationObserver(() => schedulePosSync(node));
    node._odPosObs.observe(el, { childList: true, subtree: true });
    schedulePosSync(node);
  };
  tryAttach();
}

app.registerExtension({
  name: "0DAYE.TextCacheHistoryPanel",

  // 引擎现场切换（不刷新页面）：切到 Vue → 本类折叠态节点统一收缩（否则保留旧版全平铺
  // 高度、中部大片空白）；切回旧版 → 撑回全高（否则平铺控件被折叠态短高度裁掉）。
  setup() {
    onEngineSwitch((vue) => {
      for (const n of app.graph?._nodes ?? []) {
        if (n?.comfyClass !== NODE_NAME && n?.type !== NODE_NAME) continue;
        try {
          if (n._odHp) applyPanelRootH(n._odHp); // root 像素高/flex 按新引擎重刷
          if (vue) collapseFit(n); // 内部已守卫：展开态/整节点折叠不动作
          else n.expandToFitContent?.();
        } catch (_) {}
      }
    });
  },

  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData.name !== NODE_NAME) return;

    const onNodeCreated = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function () {
      const r = onNodeCreated?.apply(this, arguments);
      autoAssignKey(this);
      attachPanel(this);
      installPosSync(this); // Vue 连线端点校正（接线/折叠后行变位，见 syncWidgetInputPos）
      applyAdvancedFallback(this);
      // 新建节点统一为实测默认尺寸 314×448；
      // 加载工作流走 configure（size 随后被保存值覆盖），不受影响。
      try { this.setSize([DEFAULT_W, DEFAULT_H]); } catch (_) {}
      // 折叠态高度自适应（仅 Nodes 2.0）：新建即收缩到折叠态实际高度（4 项 advanced 折叠
      // 后约省 100px）；同步先收一次，延迟一帧再收一次（双保险，SIM 同款）；工作流加载走
      // configure（先清 _odCreatePending）→ 延迟收缩跳过，保存尺寸不动。
      installCollapseFit(this);
      collapseFit(this);
      this._odCreatePending = true;
      setTimeout(() => {
        if (this._odCreatePending) {
          this._odCreatePending = false;
          collapseFit(this);
        }
      }, 0);
      return r;
    };

    // LiteGraph 原生创建路径（LiteGraph.createNode）在构造期触发 onNodeCreated，
    // 此时 node.id 尚未由 graph.add 分配（恒为 -1）→ autoAssignKey 写入无效；
    // graph.add 分配真实 id 后会触发 onAdded，在此补一次 key 分配（双引擎通用，无需分支）。
    // 顺带刷新引擎相关显示状态：引擎设置可【不刷新页面】随时切换（bundle 实测无 onChange/reload），
    // 若切换伴随节点重建（graph.add），此处会按当前引擎重刷面板 root 样式与 advanced surfaces；
    // applyPanelRootH / applyAdvancedFallback 均幂等，重复调用无副作用。
    const origOnAdded = nodeType.prototype.onAdded;
    nodeType.prototype.onAdded = function () {
      const ra = origOnAdded?.apply(this, arguments);
      autoAssignKey(this);
      if (this._odHp) applyPanelRootH(this._odHp);
      installPosSync(this); // 幂等；兼兜引擎现场切换伴随的节点重建
      applyAdvancedFallback(this);
      hookHistoryMax(this); // 幂等；history_index 上限始终跟随当前 history_max
      applyHistoryMaxBound(this);
      installCollapseFit(this); // 幂等；兼兜引擎现场切换伴随的节点重建
      return ra;
    };

    // 加载工作流时 configure 直接赋值、不触发 onNodeCreated 的回调逻辑，需补一次 key 分配与面板高度
    const origConfigure = nodeType.prototype.configure;
    nodeType.prototype.configure = function () {
      this._odCreatePending = false; // 工作流加载：取消延迟收缩，保存尺寸优先
      const rc = origConfigure?.apply(this, arguments);
      autoAssignKey(this);
      if (this._odHp) {
        this._odHp.h = readStoredPanelH(this); // 恢复持久化的面板高度
        applyPanelRootH(this._odHp); // Vue 模式 root 像素高随 p.h 恢复
      }
      applyAdvancedFallback(this);
      installPosSync(this); // 加载后按当前 DOM 重测连线端点（幂等）
      installCollapseFit(this); // 只装访问器不收缩：加载节点尊重保存尺寸，后续手动折叠才收缩
      hookHistoryMax(this); // 加载后 history_max 值已就位，补装钩子并收紧 history_index 上限
      applyHistoryMaxBound(this);
      refreshHistory(this); // configure 后 widget 值（含 history_key）已就位，再拉一次历史
      return rc;
    };
  },
});
