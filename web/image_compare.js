// 图像对比节点前端 viewer —— comfy_0DAYE
// 节点体内嵌预览区：A/B 两图叠加，三种对比模式（点击切换 / 划线分割 / 透明度混合）+ 交换 A/B；
// 右键菜单把 A/B 分别复制到剪贴板或保存到磁盘；信息行显示 A/B 原始分辨率（后端 ui 携带）。
//
// 架构约定（勿改坏）：
//   ① 纯 DOM widget（addDOMWidget）是双渲染引擎通用方案——不要用 LiteGraph canvas 绘制
//      （小珠光同款节点走 onDrawForeground，Nodes 2.0 的 Vue 渲染完全不走该钩子）；
//   ② 面板弹性：computeLayoutSize 只给 minHeight（两引擎同款），节点富余高度全归本 widget
//      （旧版 distributeSpace / Vue auto 行 + *:flex-1）→ 拖节点右下角图像区跟着缩放；
//      root 内联样式不得钉死 flex:none/像素高（applyRootH 只做引擎差异的最小处理）；
//   ③ 本 widget 的 computeSize 反向 getter 仅 Vue 下存在（供 node.computeSize() 累加行高，
//      值为最小总高 TOTAL_H），旧版下不存在（走 computeLayoutSize 分支）——只碰自有 widget；
//   ④ 模式/分割线位置/混合度是会话级状态（serialize:false 不入工作流 JSON）；
//      但 A/B 文件引用例外——写进 node.properties[odCmpImages] 随工作流序列化，
//      configure/onAdded 里探活后恢复（见 persistImages / restoreImages，切换标签页不丢图）。
import { app } from "../../../scripts/app.js";
import { isVueNodes, installPanelResync } from "./od_engine.js";

const NODE_NAME = "0DAYE_ImageCompare";
const BAR_H = 30; // 模式按钮行高（px）
const STAGE_H = 300; // 图像显示区高（px）
const INFO_H = 20; // 信息行高（px，A/B 分辨率）
const PAD_V = 8; // 上下留白
const TOTAL_H = BAR_H + STAGE_H + INFO_H + PAD_V; // DOM widget 总高
const DEFAULT_W = 340; // 新建节点默认宽
const STYLE_ID = "0daye-cmp-style";
const EMPTY_TEXT = "执行后显示对比图像";
// 图像引用持久化键（写 node.properties → 随工作流 JSON 序列化，切标签页/重载后可恢复）
const PROP_KEY = "odCmpImages";

function ensureStyle() {
  if (document.getElementById(STYLE_ID)) return;
  const el = document.createElement("style");
  el.id = STYLE_ID;
  el.textContent = `
    /* Vue(Nodes 2.0)：节点每行 widget 是 subgrid[min-content | minmax(80px,min-content) | minmax(125px,1fr)]，
       DOM widget 的包装 div.dom-widget 默认只落在第一子列 → 面板宽度 = 内容 min-content
       （信息行 nowrap 时≈285px），第三列 1fr 留空 =「预览压到左边一半」。
       用 :has() 让"装着本面板的包装 div"跨满两个子列：声明式，Vue 重建包装 div 时
       选择器自动重新匹配，不依赖任何 JS 轮询/观察器（JS 仅在浏览器不支持 :has 时兜底）。 */
    div.dom-widget:has(> .od-cmp){grid-column:1 / -1;min-width:0;}
    .od-cmp{width:100%;height:100%;box-sizing:border-box;display:flex;flex-direction:column;gap:4px;
      padding:4px 6px;font-family:Consolas,'Microsoft YaHei',monospace;font-size:12px;color:#cfcfd6;}
    .od-cmp-bar{flex:none;display:flex;align-items:center;gap:4px;height:${BAR_H}px;}
    .od-cmp-bar button{border:1px solid #4a4a55;background:#26262d;color:#cfcfd6;border-radius:3px;
      padding:0 8px;font-size:11px;height:22px;cursor:pointer;line-height:20px;}
    .od-cmp-bar button:hover{border-color:#7a7a88;background:#33333c;}
    .od-cmp-bar button.on{border-color:#8a6; background:#2c3a26;color:#c8e6b0;}
    .od-cmp-mix{flex:1 1 auto;min-width:0;accent-color:#8a6;display:none;}
    .od-cmp-mix.show{display:block;}
    .od-cmp-stage{flex:1 1 auto;position:relative;min-height:120px;border:1px solid #33333c;
      border-radius:3px;overflow:hidden;background:#101014;
      background-image:conic-gradient(#26262d 25%,#1c1c22 0 50%,#26262d 0 75%,#1c1c22 0);
      background-size:16px 16px;}
    .od-cmp-stage img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;display:none;
      user-select:none;-webkit-user-drag:none;}
    .od-cmp-stage img.has{display:block;}
    .od-cmp-line{position:absolute;top:0;bottom:0;width:2px;margin-left:-1px;background:#cfcfd6;
      box-shadow:0 0 4px rgba(0,0,0,.8);display:none;pointer-events:none;}
    .od-cmp-empty{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;
      color:#6b7280;font-size:12px;}
    .od-cmp-info{flex:none;height:${INFO_H}px;line-height:20px;color:#8a8f98;font-size:11px;
      white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
    .od-cmp-ctx{position:fixed;z-index:99999;min-width:150px;background:#1e1e24;border:1px solid #4a4a55;
      border-radius:4px;box-shadow:0 4px 14px rgba(0,0,0,.5);padding:4px 0;font-size:12px;color:#cfcfd6;
      font-family:Consolas,'Microsoft YaHei',monospace;}
    .od-cmp-ctx-item{padding:5px 14px;cursor:pointer;white-space:nowrap;}
    .od-cmp-ctx-item:hover{background:#33333c;}
    .od-cmp-ctx-sep{height:1px;background:#3a3a44;margin:3px 0;}
  `;
  document.head.appendChild(el);
}

// /view URL（官方 temp 预览惯例；apiURL 自动拼 host）
function viewURL(item) {
  const q = `filename=${encodeURIComponent(item.filename)}&subfolder=${encodeURIComponent(item.subfolder || "")}&type=${encodeURIComponent(item.type || "temp")}`;
  return app.api?.apiURL ? app.api.apiURL(`/view?${q}`) : `/view?${q}`;
}

// JPG 下载 URL（本插件路由：后端由全分辨率 PNG 即时转码，EXIF UserComment 嵌 CivitAI 参数串）
function jpgURL(item) {
  const q = `filename=${encodeURIComponent(item.filename)}&subfolder=${encodeURIComponent(item.subfolder || "")}&fmt=jpg`;
  return app.api?.apiURL
    ? app.api.apiURL(`/comfy_0DAYE/image_compare/download?${q}`)
    : `/comfy_0DAYE/image_compare/download?${q}`;
}

// —— 构建面板 DOM ——
function makeDom() {
  ensureStyle();
  const root = document.createElement("div");
  root.className = "od-cmp";
  const bar = document.createElement("div");
  bar.className = "od-cmp-bar";
  const mkBtn = (label, title) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.title = title || label;
    return b;
  };
  const btnSplit = mkBtn("划线", "鼠标扫过图像：分界线跟随指针，左 A 右 B（默认模式）");
  const btnMix = mkBtn("混合", "透明度混合对比");
  const btnSwap = mkBtn("A ⇄ B", "交换 A 与 B（对比方向反转）");
  const mix = document.createElement("input");
  mix.type = "range";
  mix.className = "od-cmp-mix";
  mix.min = "0";
  mix.max = "100";
  mix.value = "50";
  mix.title = "B 图透明度（0=A，100=B）";
  bar.append(btnSplit, btnMix, btnSwap, mix);

  const stage = document.createElement("div");
  stage.className = "od-cmp-stage";
  const imgA = document.createElement("img");
  const imgB = document.createElement("img");
  const line = document.createElement("div");
  line.className = "od-cmp-line";
  const empty = document.createElement("div");
  empty.className = "od-cmp-empty";
  empty.textContent = "执行后显示对比图像";
  stage.append(imgA, imgB, line, empty);

  const info = document.createElement("div");
  info.className = "od-cmp-info";
  info.textContent = "执行后显示对比图像";
  root.append(bar, stage, info);
  return { root, bar, btnSplit, btnMix, btnSwap, mix, stage, imgA, imgB, line, empty, info };
}

// —— 按当前状态刷新 stage 渲染（模式/显隐/裁剪/透明度）——
function render(p) {
  const st = p.state;
  const hasA = !!(st.images && st.images.a);
  const hasB = !!(st.images && st.images.b);
  p.empty.style.display = hasA ? "none" : "flex";
  p.btnSwap.disabled = !hasB;
  p.btnSwap.style.opacity = hasB ? "" : ".4";
  p.btnSwap.textContent = st.swapped ? "B ⇄ A" : "A ⇄ B";
  p.btnSwap.classList.toggle("on", st.swapped);
  p.btnSplit.classList.toggle("on", st.mode === "split");
  p.btnMix.classList.toggle("on", st.mode === "mix");
  p.mix.classList.toggle("show", st.mode === "mix");
  p.stage.classList.toggle("split", st.mode === "split");

  p.imgA.classList.toggle("has", hasA);
  // 模式：划线=悬停时线跟随指针、线右侧露 B（默认）；混合=B 按 mix% 叠加
  const showB = hasB && (st.mode === "mix" || (st.mode === "split" && st.hover));
  p.imgB.classList.toggle("has", showB);
  p.imgB.style.clipPath = st.mode === "split" ? `inset(0 0 0 ${st.divider}%)` : "";
  p.imgB.style.opacity = st.mode === "mix" ? String(st.mix / 100) : "";
  // 分割线是纯指示器（不可交互）：仅划线模式且悬停时显示
  p.line.style.display = st.mode === "split" && st.hover ? "block" : "none";
  p.line.style.left = `${st.divider}%`;

  renderInfo(p);
}

function renderInfo(p) {
  const st = p.state;
  if (!st.images || !st.images.a) {
    p.info.textContent = "执行后显示对比图像";
    return;
  }
  const dim = (it) => (it ? `${it.orig_width}×${it.orig_height}` : "—");
  // 信息行同样按端口身份（A=image_a / B=image_b），交换只追加「已交换」提示，
  // 避免出现「屏幕左边是 B 却标成 A 的尺寸」
  const a = st.images.a;
  const b = st.images.b;
  p.info.textContent = `A: ${dim(a)}${b ? `   B: ${dim(b)}${st.swapped ? "（已交换显示）" : ""}` : ""}`;
}

function flashInfo(p, msg) {
  const old = p.info.textContent;
  p.info.textContent = msg;
  clearTimeout(p._infoTimer);
  p._infoTimer = setTimeout(() => renderInfo(p), 1400);
}

// —— 按交换状态把图像写到 img 元素 ——
function applySources(p) {
  const st = p.state;
  const a = st.swapped ? st.images.b : st.images.a;
  const b = st.swapped ? st.images.a : st.images.b;
  if (a) p.imgA.src = viewURL(a);
  if (b) p.imgB.src = viewURL(b);
}

function setImages(node, aItem, bItem) {
  const p = node._odCmp;
  if (!p) return;
  p._restoreDone = false; // 新结果到了：允许后续 configure 再走恢复
  p.state.images = { a: aItem || null, b: bItem || null };
  p.empty.textContent = EMPTY_TEXT;
  applySources(p);
  render(p);
  persistImages(node); // 引用落 node.properties，切标签页重载后 configure 才能找回
}

// —— 图像引用持久化 / 加载后恢复（切工作流标签页丢图的根因修复，2026-11-17）——
// 背景：预览 PNG 落在 ComfyUI temp 目录（重启才清理），但 DOM widget 是 serialize:false、
//   引用只存在 p.state（纯内存）→ 切标签页时前端 loadGraphData 重建节点，引用即丢失，
//   configure 里过去静默不填 → 面板空白。修法：引用写进 node.properties（随 JSON 序列化），
//   加载后先探活（temp 文件可能已被清理），活着就原样恢复，死了显示过期提示而不是空面板。
function slimItem(it) {
  if (!it || !it.filename) return null;
  return {
    filename: it.filename,
    subfolder: it.subfolder || "",
    type: it.type || "temp",
    orig_width: it.orig_width,
    orig_height: it.orig_height,
    full: it.full ? slimItem(it.full) || undefined : undefined,
  };
}

function persistImages(node) {
  const st = node._odCmp?.state;
  if (!st) return;
  const payload = { a: slimItem(st.images?.a), b: slimItem(st.images?.b) };
  if (!node.properties) node.properties = {};
  if (!payload.a && !payload.b) delete node.properties[PROP_KEY];
  else node.properties[PROP_KEY] = payload;
}

function preloadItem(item) {
  return new Promise((res) => {
    const img = new Image();
    img.onload = () => res(true);
    img.onerror = () => res(false);
    img.src = viewURL(item);
  });
}

// 官方 nodeOutputs：前端 executed 监听对所有节点（含本节点）都执行 setNodeOutputsByExecutionId，
// 输出按「工作流一份」快照（appModeStore.changeTracker.store() 里 nodeOutputs = snapshotOutputs()），
// 切标签页回来由 changeTracker 还原 → 官方预览节点就是这样撑住的。
// 本节点过去只在 executed 时读一次 output，从不回读这份快照，所以吃不到这个机制。
function outputImages(node) {
  // 键是节点 locator id；根图节点即 String(node.id)（子图节点走 properties 兜底）
  const outs = app.nodeOutputs?.[node.id] ?? app.nodeOutputs?.[String(node.id)];
  if (!outs) return null;
  const a = outs.a_images?.[0] || null;
  const b = outs.b_images?.[0] || null;
  return a || b ? { a, b } : null;
}

async function restoreImages(node) {
  const p = node._odCmp;
  if (!p || p._restoreDone) return;
  if (p.state.images?.a) {
    p._restoreDone = true; // 已由 executed 填上，不覆盖
    return;
  }
  const saved = outputImages(node) || node.properties?.[PROP_KEY];
  if (!saved || (!saved.a && !saved.b)) return; // 数据可能还没还原（见 scheduleRestore 的重试）
  const [okA, okB] = await Promise.all([
    saved.a ? preloadItem(saved.a) : Promise.resolve(true),
    saved.b ? preloadItem(saved.b) : Promise.resolve(true),
  ]);
  p._restoreDone = true;
  if (!okA || !okB) {
    p.empty.textContent = "预览已过期（temp 文件已被清理），请重新执行";
    p.info.textContent = EMPTY_TEXT;
    return;
  }
  if (p.state.images?.a) return; // 探活期间 executed 抢先填了图
  p.state.images = { a: saved.a || null, b: saved.b || null };
  p.empty.textContent = EMPTY_TEXT;
  applySources(p);
  render(p);
}

// 官方快照在 loadGraphData 之后才写回（afterLoadNewGraph → restorePreviewsForWorkflow），
// 首帧读不到 → 按 0/400/1200ms 重试三次；成功或确认文件失效即 _restoreDone 停手
function scheduleRestore(node) {
  [0, 400, 1200].forEach((d) => setTimeout(() => restoreImages(node), d));
}

// —— 交互绑定 ——
function bindEvents(node, p) {
  const st = p.state;
  // 面板内右键 → 自定义菜单（DOM 层事件到不了画布，画布级 getExtraMenuOptions 在图像区不触发）
  p.root.addEventListener("contextmenu", (ev) => openContextMenu(node, ev));
  p.btnSplit.addEventListener("click", (ev) => {
    ev.stopPropagation();
    st.mode = "split";
    // 光标可能已在图像上（enter 事件不会再触发）——现查 :hover 兜一帧
    st.hover = !!(st.images && st.images.a) && p.stage.matches(":hover");
    render(p);
  });
  p.btnMix.addEventListener("click", (ev) => {
    ev.stopPropagation();
    st.mode = "mix";
    render(p);
  });
  p.btnSwap.addEventListener("click", (ev) => {
    ev.stopPropagation();
    if (!st.images || !st.images.b) return;
    st.swapped = !st.swapped;
    applySources(p);
    render(p);
  });
  p.mix.addEventListener("input", () => {
    st.mix = Number(p.mix.value) || 0;
    render(p);
  });
  p.mix.addEventListener("click", (ev) => ev.stopPropagation());

  // 划线（Josia 式）：分界线跟随鼠标扫过，无需拖手柄；移开图像区整幅显示 A
  p.stage.addEventListener("pointerenter", () => {
    if (st.mode === "split" && !st.hover) {
      st.hover = true;
      render(p);
    }
  });
  p.stage.addEventListener("pointerleave", () => {
    if (st.hover) {
      st.hover = false;
      render(p);
    }
  });
  p.stage.addEventListener("pointermove", (ev) => {
    if (st.mode !== "split" || !st.hover) return;
    const r = p.stage.getBoundingClientRect();
    if (r.width <= 0) return;
    const x = Math.round(Math.max(0, Math.min(100, ((ev.clientX - r.left) / r.width) * 100)));
    if (x !== st.divider) {
      st.divider = x;
      render(p);
    }
  });
}

// —— Vue / 旧版双形态：root 样式 + 布局回调（见文件头约定②③）——
// Vue 下额外要修宽度：节点 widget 行是 subgrid
//   grid-cols-[min-content_minmax(80px,min-content)_minmax(125px,1fr)]，
// 内容容器 nD 是 `col-span-2 grid grid-cols-subgrid`，DOM widget 的 div.dom-widget 默认被自动
// 放进第一子列（min-content）→ 面板宽度 = 内容 min-content（信息行 nowrap 时≈285px），
// 右侧 1fr 空着，表现为「预览压到左边一半」。显式跨满两个子列即恢复整宽。
//
// Vue 还会为可见性/行重建重新创建包装 div.dom-widget（我们的 root 被 appendChild 搬过去），
// 内联的 grid-column 写在旧 div 上就丢了 → 表现为「起初全宽，后来又变窄」。
// 2026-11-17 实测：**双击节点（折叠→展开）会连 [data-testid="node-widgets"] 整块一起重建**，
// 所以 MutationObserver 绑在那个容器上会被"连锅端"（观察器活着，但盯的是已脱离文档的旧 DOM，
// 从此再也不触发）——这就是「双击后变一半宽、切标签页又正常」的根因。
// 正解：不依赖任何可能被重建的节点做宿主，用轻量定时器做守卫（每 150ms 查一次父元素上的
// grid-column 是否还在；值相同就只读不写，开销可忽略）。onRemoved 时停止。
function fitVueGridSpan(p) {
  if (!isVueNodes()) return;
  const cell = p.root?.parentElement; // Vue 侧的网格项 div.dom-widget（可能被替换成新 div）
  if (!cell) return;
  // ① 跨满该行两个子列：否则面板宽度只能 = 内容 min-content（信息行 nowrap 时≈285px）。
  //    :has() 可用时由 CSS 声明式兜住（重建包装 div 会自动重新匹配），这里不必再写内联。
  if (!hasSpanCss()) {
    if (cell.style.gridColumn !== "1 / -1") cell.style.gridColumn = "1 / -1";
    if (cell.style.minWidth !== "0px") cell.style.minWidth = "0px";
  }
  // ② root 自身也钉住 100%，防包装层被前端改写尺寸后我们跟着缩
  if (p.root.style.width !== "100%") p.root.style.width = "100%";
  if (p.root.style.minWidth !== "0px") p.root.style.minWidth = "0px";
}

// 浏览器是否支持 :has()——支持则跨列交给 CSS（声明式、零轮询、重建即重新匹配）
let _hasCss = null;
function hasSpanCss() {
  if (_hasCss === null) {
    try {
      _hasCss = !!(window.CSS && CSS.supports && CSS.supports("selector(div:has(> .x))"));
    } catch (_) {
      _hasCss = false;
    }
  }
  return _hasCss;
}

function watchVueSpan(p) {
  if (!isVueNodes() || p._spanTimer || hasSpanCss()) return; // CSS 兜住了，无需轮询
  const tick = () => {
    try {
      if (!document.hidden) fitVueGridSpan(p);
    } catch (_) {}
    p._spanTimer = setTimeout(tick, 150);
  };
  tick();
}

function unwatchVueSpan(p) {
  try {
    clearTimeout(p?._spanTimer);
    p?._spanObs?.disconnect();
  } catch (_) {}
  if (p) {
    p._spanTimer = null;
    p._spanObs = null;
  }
}

function applyRootH(p) {
  // 弹性面板：旧版 root height:100% 由前端定高的 wrapper 撑满；
  // Vue 侧清掉内联残留，让包装层 *:flex-1 + grid auto 行自然拉伸（不能 flex:none 钉死）
  p.root.style.flex = "";
  p.root.style.height = isVueNodes() ? "" : "100%";
  fitVueGridSpan(p);
}

// 让前端永远读不到 stale 的 widget.width：前端公式 = (widget.width ?? node.width) - margin*2，
// `widget.width` 有值就压过 node.width（实测残留旧值）。装成只读 getter 现查 node.size[0]，谁 set 都无效。
// 只动这一个字段，不写任何 CSS。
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

// 把 root 的宽度钉成「节点宽 - 20」像素（两侧各 10 由包装层 margin 提供）。值有上界 = 节点宽，
// 不会像「清空宽度交给 CSS」那样被上层容器撑满。
function pinRootW(node, p) {
  if (!p?.root || !node) return;
  const nw = Math.round(Number(node.size?.[0])) || 0;
  if (nw < 80) return;
  const want = `${nw - 20}px`;
  if (p.root.style.width !== want) p.root.style.width = want;
}

function attachCompare(node) {
  if (node._odCmp) {
    applyRootH(node._odCmp);
    // 重复调用/热重载：补一次宽度锁定与像素宽，别直接返回
    lockWidgetWidth(node._odCmp.widget);
    pinRootW(node, node._odCmp);
    return;
  }
  const p = makeDom();
  p.state = { mode: "split", divider: 50, mix: 50, swapped: false, hover: false, images: null };
  node._odCmp = p;
  const widget = node.addDOMWidget("0daye_compare", "compare", p.root, {
    serialize: false,
    hideOnZoom: false,
    getMinHeight: () => TOTAL_H,
  });
  // 弹性布局回调（拖节点右下角 → 图像区跟着缩放）：两引擎同款规格，只给 minHeight 不给 maxHeight——
  //   旧版：本节点唯一 widget，distributeSpace 把节点富余高度全分给它（maxSize 缺省 ∞）；
  //   Vue：函数存在 → hasLayoutSize=true → auto 行随 grid 拉伸，包装层 *:flex-1 把 root 撑满。
  // （历史面板的「钉死防拉伸」教训在此反用：那边要保文本框不动、面板独占增量；这边唯一 widget
  //   就是拉伸目标，必须放开 maxSize。两处不可互相照搬。）
  Object.defineProperty(widget, "computeLayoutSize", {
    configurable: true,
    get() {
      return () => ({ minHeight: TOTAL_H, minWidth: 1 });
    },
    set() {},
  });
  Object.defineProperty(widget, "computeSize", {
    configurable: true,
    get() {
      return isVueNodes() ? (w) => [w ?? 1, TOTAL_H] : undefined;
    },
    set() {},
  });
  applyRootH(p);
  // —— 修「面板比节点宽/窄」（2026-11-17 实测）：前端覆盖层每帧算
  // wrapperW = (widget.width ?? node.width) - margin*2；`widget.width` 有值就压过 node.width，
  // 而它是**残留旧值**（节点被缩放过、字段没跟着更新）→ 包装层永远按旧宽画。
  // 这里只同步这个字段（不写任何 CSS），并在属性面板开关/选中变化/画布 resize 后重推一次。
  const syncPanelWidth = () => {
    const pp = node._odCmp;
    if (!pp?.widget) return;
    const nw = Math.round(Number(node.size?.[0])) || 0;
    if (nw >= 80 && pp.widget.width !== nw) pp.widget.width = nw;
  };
  // 兜底且决定性的一招：**直接写 root 的像素宽**（= 节点宽 - 20，两侧留白由包装层 margin 提供）。
  // 前端每帧会重写包装层（实测 #354 nodeW=756 而包装层按 352 算 → 只占 1/3 宽），但 root 的内联
  // 样式前端不碰；值有界，不会像清空宽度那样被父容器撑满（上次横贯画布就是这么来的）。
  // root 与包装层共享同一 transform，故「单位」与「px」同尺度，渲染宽 = (nw-20)*scale 与节点一致。
  pinRootW(node, p);
  lockWidgetWidth(widget);
  syncPanelWidth();
  const reflow = () => {
    syncPanelWidth();
    pinRootW(node, p);
  };
  installPanelResync(node, reflow);
  // 拖节点缩放时也要同步（旧版前端不保证把 widget.width 更新到新尺寸）
  if (!node._odCmpWidthHook) {
    node._odCmpWidthHook = true;
    const prevResize = node.onResize;
    node.onResize = function () {
      const r = prevResize?.apply(this, arguments);
      try { reflow(); } catch (_) {}
      return r;
    };
  }
  // 首帧 element 还没挂进 Vue 网格（parentElement 为空）→ 延迟补一次跨列；
  // 面板可见性切换会让 Vue 重新 appendChild，再补一次兜住
  setTimeout(() => fitVueGridSpan(p), 0);
  setTimeout(() => fitVueGridSpan(p), 300);
  watchVueSpan(p);
  bindEvents(node, p);
  render(p);
}

// —— 剪贴板 / 保存（右键菜单回调）——
async function fetchBlob(item) {
  const r = await fetch(viewURL(item));
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.blob();
}
async function toPngBlob(blob) {
  if (blob.type === "image/png") return blob;
  const bmp = await createImageBitmap(blob);
  const c = document.createElement("canvas");
  c.width = bmp.width;
  c.height = bmp.height;
  c.getContext("2d").drawImage(bmp, 0, 0);
  bmp.close?.();
  return new Promise((res, rej) =>
    c.toBlob((b) => (b ? res(b) : rej(new Error("canvas.toBlob 失败"))), "image/png"));
}
async function copyImage(node, item, tag) {
  try {
    const png = await toPngBlob(await fetchBlob(item));
    await navigator.clipboard.write([new ClipboardItem({ "image/png": png })]);
    flashInfo(node._odCmp, `${tag} 已复制到剪贴板`);
  } catch (e) {
    alert(`复制 ${tag} 失败：${e.message}`);
  }
}
async function saveImage(node, item, tag) {
  try {
    const src = item.full || item; // 全分辨率文件（未下采样时=预览文件本身），带工作流元数据
    const blob = await fetchBlob(src);
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = src.filename || `0DAYE_${tag}.png`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 3000);
    flashInfo(node._odCmp, `${tag} 已保存`);
  } catch (e) {
    alert(`保存 ${tag} 失败：${e.message}`);
  }
}

// 保存 JPG（内嵌 CivitAI 参数串，不含工作流 JSON）：后端从全分辨率 PNG 即时转码，
// 文件名与源 PNG 同名换扩展名（与图像缓存节点的 0DAYE_cache_* 命名习惯对齐）
async function saveJpg(node, item, tag) {
  try {
    const src = item.full || item;
    const r = await fetch(jpgURL(src));
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${(src.filename || `0DAYE_${tag}`).replace(/\.[^.]+$/, "")}.jpg`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 3000);
    flashInfo(node._odCmp, `${tag} 已保存 JPG（含参数）`);
  } catch (e) {
    alert(`保存 ${tag} JPG 失败：${e.message}`);
  }
}

function openImage(item) {
  // 新标签页打开全分辨率原图（与「保存」同源：full 缺失时=预览文件本身即全分辨率）
  window.open(viewURL(item.full || item), "_blank");
}

// —— 面板内自定义右键菜单（DOM 层，双引擎通用）——
// DOM widget 覆盖层会把右键事件吃掉，画布级 getExtraMenuOptions 在图像区不触发
//（小珠光图像画在 canvas 上所以能弹，本节点是 DOM 架构，走不了那条路）→ 面板上自制浮层菜单。
let ctxMenuEl = null;
function closeContextMenu() {
  ctxMenuEl?.remove();
  ctxMenuEl = null;
  document.removeEventListener("pointerdown", onCtxOutside, true);
  document.removeEventListener("keydown", onCtxEscape, true);
}
function onCtxOutside(ev) {
  if (ctxMenuEl && !ctxMenuEl.contains(ev.target)) closeContextMenu();
}
function onCtxEscape(ev) {
  if (ev.key === "Escape") closeContextMenu();
}
function openContextMenu(node, ev) {
  const st = node._odCmp?.state;
  if (!st?.images?.a) return; // 未执行的图：不拦截，保留浏览器原生菜单
  ev.preventDefault();
  ev.stopPropagation();
  closeContextMenu();

  // 菜单取图按「输入端口身份」：A 恒指 image_a、B 恒指 image_b，不跟随 A⇄B 交换
  // （交换只是屏幕叠放顺序；跟着交换会让「保存 A」拿到 B 端口文件，且文件名仍是
  //   0DAYE_Compare_B_*，落盘后与输入口对不上——2026-11-17 用户实测反馈）
  const a = st.images.a;
  const b = st.images.b;
  const menu = document.createElement("div");
  menu.className = "od-cmp-ctx";
  const addItem = (label, fn) => {
    const it = document.createElement("div");
    it.className = "od-cmp-ctx-item";
    it.textContent = label;
    it.addEventListener("click", () => {
      closeContextMenu();
      fn();
    });
    menu.appendChild(it);
  };
  const addSep = () => {
    const s = document.createElement("div");
    s.className = "od-cmp-ctx-sep";
    menu.appendChild(s);
  };
  addItem("打开 A 图像", () => openImage(a));
  addItem("复制 A 到剪贴板", () => copyImage(node, a, "A"));
  addItem("保存 A 图片", () => saveImage(node, a, "A"));
  addItem("保存 A JPG（含参数）", () => saveJpg(node, a, "A"));
  if (b) {
    addSep();
    addItem("打开 B 图像", () => openImage(b));
    addItem("复制 B 到剪贴板", () => copyImage(node, b, "B"));
    addItem("保存 B 图片", () => saveImage(node, b, "B"));
    addItem("保存 B JPG（含参数）", () => saveJpg(node, b, "B"));
  }

  document.body.appendChild(menu);
  ctxMenuEl = menu;
  // 视口内钳位（先显示再量尺寸）
  const r = menu.getBoundingClientRect();
  menu.style.left = `${Math.min(ev.clientX, window.innerWidth - r.width - 4)}px`;
  menu.style.top = `${Math.min(ev.clientY, window.innerHeight - r.height - 4)}px`;
  document.addEventListener("pointerdown", onCtxOutside, true);
  document.addEventListener("keydown", onCtxEscape, true);
}

app.registerExtension({
  name: "0DAYE.ImageCompare.Viewer",

  // 执行完成：读 ui.a_images / b_images（各取第一张），刷新对应节点预览
  setup() {
    app.api.addEventListener("executed", (e) => {
      try {
        const id = e.detail?.node ?? e.detail?.display_node;
        const n = app.graph?.getNodeById?.(id);
        if (!n || (n.comfyClass !== NODE_NAME && n.type !== NODE_NAME)) return;
        const out = e.detail?.output;
        if (!out) return;
        setImages(n, out.a_images?.[0], out.b_images?.[0]);
      } catch (_) {}
    });
  },

  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData.name !== NODE_NAME) return;

    const onNodeCreated = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function () {
      const r = onNodeCreated?.apply(this, arguments);
      try {
        attachCompare(this);
        // 新建默认尺寸（新前端 onNodeCreated 时 size=[0,0]，setSize 会被跳过 → 延迟一帧，SIM 同款）
        setTimeout(() => {
          if (this._odConfigured) return; // 工作流加载节点保留保存尺寸
          try { this.setSize([DEFAULT_W, TOTAL_H]); } catch (_) {}
        }, 0);
      } catch (_) {}
      return r;
    };

    // configure（加载工作流 / 切回标签页）：properties 里存了上次执行的文件引用 → 探活后恢复；
    // temp 文件已被清理时显示「预览已过期」，不退化成空面板（2026-11-17 修复切标签页丢图）
    const origConfigure = nodeType.prototype.configure;
    nodeType.prototype.configure = function () {
      this._odConfigured = true;
      const rc = origConfigure?.apply(this, arguments);
      try {
        if (this._odCmp) {
          applyRootH(this._odCmp);
          render(this._odCmp);
          scheduleRestore(this);
        }
      } catch (_) {}
      return rc;
    };

    // onAdded：graph.add 分配真实 id 后触发；重刷双形态（兼兜引擎现场切换的节点重建）
    // 复制/粘贴节点走 onAdded 而非 configure，恢复探测也挂这里（_restoreProbed 幂等，重复调用无害）
    const origOnAdded = nodeType.prototype.onAdded;
    nodeType.prototype.onAdded = function () {
      const ra = origOnAdded?.apply(this, arguments);
      try {
        if (this._odCmp) {
          applyRootH(this._odCmp);
          render(this._odCmp);
          scheduleRestore(this);
        }
      } catch (_) {}
      return ra;
    };

    // 节点被移除：断开跨列观察器，避免观察器泄漏（重建/撤销节点时触发）
    const origOnRemoved = nodeType.prototype.onRemoved;
    nodeType.prototype.onRemoved = function () {
      try {
        if (this._odCmp) unwatchVueSpan(this._odCmp);
      } catch (_) {}
      return origOnRemoved?.apply(this, arguments);
    };

    // 右键菜单（节点级官方 API，非画布猴子补丁；在预览图上右键同样命中本节点菜单）：
    // A/B 分别「打开图像」+「复制到剪贴板」+「保存图片」，未执行的图不出现对应项
    nodeType.prototype.getExtraMenuOptions = function (_, options) {
      const st = this._odCmp?.state;
      if (!st?.images) return;
      const items = [];
      // 同上：按端口身份取图（A=image_a / B=image_b），不跟随 A⇄B 交换
      const a = st.images.a;
      const b = st.images.b;
      if (a) {
        items.push(
          { content: "打开 A 图像", callback: () => openImage(a) },
          { content: "复制 A 到剪贴板", callback: () => copyImage(this, a, "A") },
          { content: "保存 A 图片", callback: () => saveImage(this, a, "A") },
          { content: "保存 A JPG（含参数）", callback: () => saveJpg(this, a, "A") },
        );
      }
      if (b) {
        items.push(
          { content: "打开 B 图像", callback: () => openImage(b) },
          { content: "复制 B 到剪贴板", callback: () => copyImage(this, b, "B") },
          { content: "保存 B 图片", callback: () => saveImage(this, b, "B") },
          { content: "保存 B JPG（含参数）", callback: () => saveJpg(this, b, "B") },
        );
      }
      if (items.length) {
        options.push(...items);
      }
    };
  },
});
