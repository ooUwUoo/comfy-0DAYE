// 图像缓存预览节点前端面板 —— comfy_0DAYE
// 节点体内：大图预览区 + 历史缩略图条 + 操作栏。
// 缩略图条按容器宽度自适应每页数量（拖节点边框实时增减），操作栏提供
// 「最新页/上一页/下一页/最旧页」翻页、「上一张/下一张」单图导航与「清空」。
// 新图到达时强制回到最新（第 1 页、第 1 张）。
//
// 架构约定（勿改坏，与 image_compare.js 同源）：
//   ① 纯 DOM widget（addDOMWidget）双渲染引擎通用；不要用 LiteGraph canvas 绘制
//      （Nodes 2.0 的 Vue 渲染完全不走 onDrawForeground）；
//   ② 面板弹性：computeLayoutSize 只给 minHeight —— 旧版 distributeSpace 把节点富余
//      高度全给本 widget（maxSize 缺省 ∞），Vue 下函数存在 → auto 行随 grid 拉伸 +
//      包装层 *:flex-1 撑满；root 内联样式不得钉死 flex:none/像素高；
//   ③ computeSize 反向 getter 仅 Vue 下存在（供 node.computeSize 累加行高）；
//   ④ 图片走本插件自定义路由 /comfy_0DAYE/image_cache/view（官方 /view 只认
//      output/temp/input，读不到 user/0DAYE 缓存目录）；
//   ⑤ 索引顺序：后端 drawers 恒为「最新在前」，故 index 0 = 最新一张；
//      缩略图条内按 index 升序渲染（左新右旧），与「上一张=更新、下一张=更旧」的
//      时间轴直觉一致。
import { app } from "../../../scripts/app.js";
import { isVueNodes, installCollapseFit, onEngineSwitch } from "./od_engine.js";

const NODE_NAME = "0DAYE_ImageCachePreview";
// 高级整合版节点：预览面板 + 一键保存共用本文件的面板实现（旧节点行为不变）
const NODE_SAVE = "0DAYE_ImageCacheSave";
const NODE_NAMES = new Set([NODE_NAME, NODE_SAVE]);
function isSaveNode(node) {
  return node?.comfyClass === NODE_SAVE || node?.type === NODE_SAVE;
}
// 正在保存的 gid：点击后立即禁用按钮直到返回，避免连点并发写两份
const savingGids = new Set();
// 旧预览节点没有保存参数控件（filename_prefix/save_png/extra_format/quality/embed_* 全缺）：
// 「保存这张」固定用官方默认口径 —— 与后端 image_cache_save._DEFAULTS 对齐
// （ComfyUI 前缀 + PNG + JPEG + CivitAI 元数据），只有 JPG 画质固定 90
// （高于整合节点默认 85）。显式全字段下发，避免前后端默认值漂移。
const PREVIEW_SAVE_CFG = Object.freeze({
  prefix: "ComfyUI",
  save_png: true,
  extra_format: "JPEG",
  quality: 90,
  mode: "CivitAI 元数据",
  embed_parameters: true,
  embed_lora: true,
  embed_workflow: false,
  save_workflow_json: false,
  sanitize: true,
  positive_node_id: -1,
  negative_node_id: -1,
  sampler_node_id: -1,
  seed_override: -1,
  steps_override: -1,
  model_node_id: -1,
  lora_node_id: -1,
  lora_override: "",
});
const THUMB_W = 56; // 缩略图边长（px）
const THUMB_H = 56;
const THUMB_GAP = 4; // 缩略图间距
const THUMB_ROW_H = THUMB_H + 8; // 缩略图条总高（含上下留白）
const PAGER_H = 30; // 操作栏高（px，窄节点换行时自然增高）
const STAGE_MIN = 160; // 正常态希望的大图最小高；只用于 tiny 阈值，不参与布局最小高
const PAD_V = 8; // 上下留白（padding 4×2）
const GAP = 8; // flex gap 总和（gap:4px × 2 个间距）
// tiny 阈值：低于「正常大图最小高 + 缩略图条 + 操作栏 + 留白/间距」时进入紧凑模式
const TOTAL_MIN = STAGE_MIN + THUMB_ROW_H + PAGER_H + PAD_V;
// DOM widget 的内容最小高：缩略图条 + 操作栏 + 留白/间距（大图区 min-height:0，可被压到 0）。
// 合并节点另加 28px 标签条；这样任何允许的最小尺寸下缩略图条与操作栏都完整可见。
const MIN_CONTENT = THUMB_ROW_H + PAGER_H + PAD_V + GAP;
// 紧凑态（.od-icp.tiny）的实际行高：CSS 直接引用这两个常量，保证“最小高预算”与“真实可见行高”
// 永远一致（改一处两处同步）。紧凑态预算 = 32 + 22 + 8 + 8 = 70；正常态 = 64 + 30 + 8 + 8 = 110。
// 两态的大图区最小高都是 0（可被压到 0），预算里只算缩略图条 + 操作栏 + 留白/间隙。
const TINY_THUMB_ROW_H = 32;
const TINY_PAGER_H = 22;
const TINY_CONTENT = TINY_THUMB_ROW_H + TINY_PAGER_H + PAD_V + GAP;
// 拖拽手势标志：指针按下→抬起之间一律不 setSize（拖到一半被钳回去就是“弹跳感”）。
// 抬起后由 settleAfterGesture() 统一校正一次；两引擎通用，不需要知道 resize 手柄在哪。
let odPointerDown = false;
// 校正迟滞：与目标高差 ≤4px 视为已到位，不 setSize（避免 1–2px 反复拉锯）。
const SETTLE_PX = 4;

// —— 标签分页（仅整合节点）——
// 第 1 页「预览」= 标签条 + 预览面板 + save_to_disk + 缓存高级参数；
// 第 2 页「保存参数设置」= 保存类 widget + filename_prefix 下的前缀助手面板。
// 隐藏原生 widget 只改 `_visibility.surfaces`（canvas/vueNode/panel → never），
// 绝不动 widget.hidden / options.hidden / 从 node.widgets 删除，保证序列化槽位不变。
const TAB_H = 28;
const TAB_PREVIEW = "preview";
const TAB_SAVE = "save";
const SAVE_PAGE_WIDGETS = [
  "filename_prefix", "save_png", "extra_format", "quality", "mode",
  "embed_parameters", "embed_lora", "embed_workflow", "save_workflow_json", "sanitize",
  "positive_node_id", "negative_node_id", "sampler_node_id", "model_node_id",
  "lora_node_id", "lora_override", "seed_override", "steps_override",
  "positive_text", "negative_text",
];
const TAB_DOM_NAMES = new Set(["0daye_tabs", "0daye_imagecache", "0daye_prefixhelper"]);

// —— advanced 折叠兜底（与 save_image_metadata.js 同款机制，实测踩坑勿删）——
// 后端已给 history_key/store_full_image 声明 advanced=True，但新前端 V1→V2 转换层可能丢标记；
// 补写 options.advanced + _visibility.surfaces（canvas 面必须保持 'shown'，否则旧版画得出点不动）。
const ADV_WIDGETS = ["history_key", "store_full_image", "history_max"];
function applyAdvancedFallback(node) {
  for (const name of ADV_WIDGETS) {
    const w = node?.widgets?.find((x) => x?.name === name);
    if (!w) continue;
    if (node._odTabHidden?.has(w)) continue; // 分页隐藏优先，别把隐藏控件重新点亮
    if (w.options) w.options.advanced = true;
    const vis = w._visibility ?? w.visibility;
    if (vis?.surfaces) {
      vis.surfaces.canvas = "shown";
      vis.surfaces.vueNode = "advanced";
      vis.surfaces.panel = "advanced";
    }
  }
}
const DEFAULT_W = 360; // 新建节点默认宽
const DEFAULT_H = 430; // 新建节点默认高
// 整合节点：预览区 + 前缀助手面板 + 余量；尺寸唯一属主在本文件（save_image_metadata.js
// 对新节点跳过它自己的 setSize/ensurePanelSpace，避免两处同帧抢尺寸）
const DEFAULT_H_SAVE = 660;
const STYLE_ID = "0daye-icp-style";

function ensureStyle() {
  if (document.getElementById(STYLE_ID)) return;
  const el = document.createElement("style");
  el.id = STYLE_ID;
  el.textContent = `
    /* Vue(Nodes 2.0)：DOM widget 的包装 div.dom-widget 默认落 subgrid 第一子列(min-content)，
   宽度只由内容决定、节点拉宽时不跟随。:has() 声明式跨满两列，重建包装 div 自动重新匹配。 */
div.dom-widget:has(> .od-icp){grid-column:1 / -1;min-width:0;}
/* 标签条：固定 28px，margin:0（旧引擎元素高 = computedHeight - margin*2） */
.od-tabs{display:flex;align-items:stretch;gap:4px;height:${TAB_H}px;margin:0;padding:2px 0;
      box-sizing:border-box;font-family:Consolas,'Microsoft YaHei',monospace;font-size:12px;}
.od-tabs button{flex:1 1 0;min-width:0;border:1px solid #3a3a44;background:#1c1c22;color:#a9a9b4;
      border-radius:3px;cursor:pointer;font:inherit;line-height:1;padding:0 6px;}
.od-tabs button:hover{border-color:#6a6a78;color:#dedee6;}
.od-tabs button.on{border-color:#8a6;background:#26301f;color:#cfe8c0;}
.od-icp{width:100%;height:100%;box-sizing:border-box;display:flex;flex-direction:column;gap:4px;
      padding:4px 6px;font-family:Consolas,'Microsoft YaHei',monospace;font-size:12px;color:#cfcfd6;
      overflow:hidden;min-width:0;min-height:0;}
    /* 大图区必须留在正常流里：flex:1 + min-height:0，空间不足时先收缩大图，
       绝不能让绝对定位/负边距把下方缩略图条与操作栏压到它后面。 */
    .od-icp-stage{flex:1 1 0;position:relative;min-height:0;border:1px solid #33333c;
      border-radius:3px;overflow:hidden;background:#101014;
      background-image:conic-gradient(#26262d 25%,#1c1c22 0 50%,#26262d 0 75%,#1c1c22 0);
      background-size:16px 16px;}
    .od-icp-stage img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;display:none;
      user-select:none;-webkit-user-drag:none;}
    .od-icp-badge{position:absolute;right:4px;bottom:4px;padding:0 5px;border-radius:3px;
      background:rgba(12,12,16,.72);color:#cfcfd6;font-size:11px;line-height:16px;display:none;
      pointer-events:none;}
    /* 左下角像素尺寸角标：原图宽高（后端条目 w/h），与右下角序号角标同款样式 */
    .od-icp-dim{position:absolute;left:4px;bottom:4px;padding:0 5px;border-radius:3px;
      background:rgba(12,12,16,.72);color:#cfcfd6;font-size:11px;line-height:16px;display:none;
      pointer-events:none;}
    /* 一键保存（两个节点都有）：大图右上角浮动按钮 + 整合节点的自动保存角标 */
    .od-icp-save{position:absolute;right:4px;top:4px;display:none;z-index:4;
      border:1px solid #4a4a55;background:rgba(30,30,36,.9);color:#cfcfd6;border-radius:3px;
      padding:0 8px;font-size:11px;height:22px;line-height:20px;cursor:pointer;
      font-family:Consolas,'Microsoft YaHei',monospace;}
    .od-icp-save:hover:not(:disabled){border-color:#7a7a88;background:#33333c;}
    .od-icp-save:disabled{opacity:.55;cursor:default;}
    .od-icp-save.saved{border-color:#5a7a4a;color:#cfe8c0;}
    .od-icp-auto{position:absolute;left:4px;top:4px;display:none;z-index:4;pointer-events:none;
      padding:0 5px;border-radius:3px;background:rgba(60,40,20,.85);color:#f0d0a0;
      font-size:11px;line-height:16px;}
    .od-icp-empty{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;
      color:#6b7280;font-size:12px;}
    .od-icp-thumbs{flex:none;height:${THUMB_ROW_H}px;display:flex;align-items:center;gap:${THUMB_GAP}px;
      overflow:hidden;padding:0 1px;}
    .od-icp-thumbs:empty{visibility:hidden;}
    .od-icp-thumb{position:relative;flex:none;width:${THUMB_W}px;height:${THUMB_H}px;border:1px solid #3a3a44;border-radius:2px;
      overflow:hidden;cursor:pointer;box-sizing:border-box;background:#1c1c22;}
    .od-icp-thumb:hover{border-color:#7a7a88;}
    .od-icp-thumb.on{border-color:#8a6;box-shadow:0 0 0 1px #8a6 inset;}
    .od-icp-thumb img{width:100%;height:100%;object-fit:cover;display:block;user-select:none;
      -webkit-user-drag:none;}
    .od-icp-thumb .od-icp-sv{position:absolute;right:2px;top:2px;width:7px;height:7px;
      border-radius:50%;background:#8ac47a;box-shadow:0 0 0 1px rgba(12,12,16,.8);pointer-events:none;}
    /* 失效条目：大图源（output 里那份）已不存在 → 灰化 + 明确角标，条目不自动删除 */
    .od-icp-thumb.broken{border-color:#6a4a4a;opacity:.8;}
    .od-icp-thumb .od-icp-bad{position:absolute;inset:0;display:flex;align-items:center;
      justify-content:center;background:rgba(12,12,16,.62);color:#e09090;font-size:10px;
      letter-spacing:1px;pointer-events:none;}
    .od-icp-pager{flex:0 0 auto;display:flex;align-items:center;flex-wrap:nowrap;gap:4px;
      min-height:${PAGER_H}px;overflow-x:auto;overflow-y:hidden;scrollbar-width:none;}
    .od-icp-pager::-webkit-scrollbar{display:none;}
    /* 小尺寸极简：缩略图条降高、操作栏紧凑，仍保留单行，绝不叠到大图后面 */
    .od-icp.tiny .od-icp-thumbs{height:${TINY_THUMB_ROW_H}px;}
    .od-icp.tiny .od-icp-thumb{width:${TINY_THUMB_ROW_H - 4}px;height:${TINY_THUMB_ROW_H - 4}px;}
    .od-icp.tiny .od-icp-pager{min-height:${TINY_PAGER_H}px;gap:3px;}
    .od-icp.tiny .od-icp-pager button{height:18px;line-height:16px;font-size:10px;padding:0 4px;}
    .od-icp.tiny .od-icp-page{font-size:10px;min-width:28px;}
    .od-icp-pager button{flex:none;border:1px solid #4a4a55;background:#26262d;color:#cfcfd6;
      border-radius:3px;padding:0 6px;font-size:11px;height:22px;line-height:20px;cursor:pointer;}
    .od-icp-pager button:hover:not(:disabled){border-color:#7a7a88;background:#33333c;}
    .od-icp-pager button:disabled{opacity:.35;cursor:default;}
    .od-icp-pager button.danger:hover{border-color:#a06060;background:#3a2a2c;color:#f0d0d0;}
    .od-icp-page{flex:none;min-width:34px;text-align:center;color:#8a8f98;font-size:11px;}
    .od-icp-sep{flex:none;width:1px;height:14px;background:#3a3a44;margin:0 2px;}
    .od-icp-ctx{position:fixed;z-index:99999;min-width:150px;background:#1e1e24;border:1px solid #4a4a55;
      border-radius:4px;padding:3px 0;box-shadow:0 4px 16px rgba(0,0,0,.5);
      font-family:Consolas,'Microsoft YaHei',monospace;font-size:12px;color:#cfcfd6;}
    .od-icp-ctx-item{padding:5px 14px;cursor:pointer;white-space:nowrap;}
    .od-icp-ctx-item:hover{background:#33333c;}
    /* 纯状态说明项：不可点击、无 hover 反馈（失效条目的「原文件不存在」提示） */
    .od-icp-ctx-item.note{color:#8a8f98;cursor:default;}
    .od-icp-ctx-item.note:hover{background:transparent;}
  `;
  document.head.appendChild(el);
}

// 缓存图片 URL（自定义路由，见 image_cache_preview.py 注释）
function viewURL(id, kind) {
  const q = `id=${encodeURIComponent(id)}&kind=${kind}`;
  return app.api?.apiURL
    ? app.api.apiURL(`/comfy_0DAYE/image_cache/view?${q}`)
    : `/comfy_0DAYE/image_cache/view?${q}`;
}

// 原图下载 URL（fmt=png 直接回传全分辨率 PNG；fmt=jpg 后端即时转码，含 CivitAI 参数串）。
// quality 整合节点读自己的 quality 控件；旧预览节点没有该控件 → 固定 90（与「保存这张」一致）。
function downloadURL(id, fmt, quality) {
  const q = `id=${encodeURIComponent(id)}&fmt=${fmt}` + (quality > 0 ? `&quality=${quality}` : "");
  return app.api?.apiURL
    ? app.api.apiURL(`/comfy_0DAYE/image_cache/download?${q}`)
    : `/comfy_0DAYE/image_cache/download?${q}`;
}

// —— 构建面板 DOM ——
function makeDom() {
  ensureStyle();
  const root = document.createElement("div");
  root.className = "od-icp";

  const stage = document.createElement("div");
  stage.className = "od-icp-stage";
  const big = document.createElement("img");
  const badge = document.createElement("div");
  badge.className = "od-icp-badge";
  // 左下角：原图像素尺寸（w×h）
  const dim = document.createElement("div");
  dim.className = "od-icp-dim";
  const empty = document.createElement("div");
  empty.className = "od-icp-empty";
  empty.textContent = "执行后显示图像";
  // 一键保存按钮：两个节点都显示（旧预览节点按固定默认配置保存）；
  // 「自动保存：开」角标只在整合节点显示
  const saveBtn = document.createElement("button");
  saveBtn.type = "button";
  saveBtn.className = "od-icp-save";
  saveBtn.textContent = "保存这张";
  saveBtn.title = "把当前这张按本节点的保存设置写入 output（不是下载到浏览器）";
  const autoChip = document.createElement("div");
  autoChip.className = "od-icp-auto";
  autoChip.textContent = "自动保存：开";
  autoChip.title = "save_to_disk 已打开：每次执行都会按保存设置写入 output";
  stage.append(big, badge, dim, empty, saveBtn, autoChip);
  // 大图恒用 _p（预览图），从不读 _f：保存成功后清理 _f 不影响大图显示。
  // 仅当 _p 文件缺失（极端情况）才降级到 _t，避免出现空白。
  big.addEventListener("error", () => {
    const gid = big.dataset.gid;
    if (!gid) return;
    const thumb = viewURL(gid, "thumb");
    if (big.getAttribute("src") !== thumb) big.src = thumb;
  });

  const thumbs = document.createElement("div");
  thumbs.className = "od-icp-thumbs";

  const pager = document.createElement("div");
  pager.className = "od-icp-pager";
  const mkBtn = (label, title, act) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.title = title || label;
    b.dataset.act = act;
    return b;
  };
  const btnNewest = mkBtn("⏮", "跳到最新一页（第 1 页）", "newest");
  const btnPrevPage = mkBtn("‹", "上一页（更新的图）", "prevpage");
  const pageLabel = document.createElement("span");
  pageLabel.className = "od-icp-page";
  pageLabel.textContent = "1/1";
  const btnNextPage = mkBtn("›", "下一页（更旧的图）", "nextpage");
  const btnOldest = mkBtn("⏭", "跳到最旧一页（最后一页）", "oldest");
  const sep = document.createElement("span");
  sep.className = "od-icp-sep";
  const btnPrevImg = mkBtn("◀ 上一张", "上一张（更新的一张，跨页自动翻页）", "previmg");
  const btnNextImg = mkBtn("下一张 ▶", "下一张（更旧的一张，跨页自动翻页）", "nextimg");
  const btnClear = mkBtn("清空", "清空本节点的历史记录（仅清除本节点列表，不影响其它节点）", "clear");
  btnClear.classList.add("danger");
  const btnCleanup = mkBtn("清理未引用", "清理未被任何抽屉引用、且原图已保存或已失效的缓存（不会删除 output 已保存文件）", "cleanup");
  btnCleanup.classList.add("od-icp-cleanup");
  const btnBroken = mkBtn("清理失效", "清理本节点里大图源已失效的条目（output 里那份文件已被删除），含其缩略图；需先确认", "broken");
  btnBroken.classList.add("od-icp-cleanup");
  pager.append(btnNewest, btnPrevPage, pageLabel, btnNextPage, btnOldest, sep,
    btnPrevImg, btnNextImg, btnClear, btnCleanup, btnBroken);

  root.append(stage, thumbs, pager);
  return {
    root, stage, big, badge, dim, empty, thumbs, pager, saveBtn, autoChip,
    btnNewest, btnPrevPage, btnNextPage, btnOldest, btnPrevImg, btnNextImg, btnClear,
    btnCleanup, btnBroken, pageLabel,
  };
}

// —— 每页容量：按面板 root 实际宽度计算 ——
// 基准用 root（宽度由 applyRootH 钉在节点框内）而非 thumbs.clientWidth——
// 若读被内容撑宽的 thumbs，会形成「越宽越多、越多越宽」的恶性循环（2026-10-25 横向穿出根因之一）
function calcPerPage(p) {
  const w = (p.root?.clientWidth || 0) - 12; // 扣 root 横向 padding 6+6
  if (w <= 0) return p.state.perPage || 6; // Vue 尚未挂载时兜底
  return Math.max(1, Math.floor((w + THUMB_GAP) / (THUMB_W + THUMB_GAP)));
}

function pageCount(st) {
  return Math.max(1, Math.ceil(st.items.length / st.perPage));
}

function pageOfIndex(index, perPage) {
  return Math.floor(Math.max(0, index) / perPage);
}

// —— 渲染：大图 ——
function renderBig(p) {
  const st = p.state;
  const total = st.items.length;
  const has = total > 0;
  p.empty.style.display = has ? "none" : "flex";
  p.big.style.display = has ? "block" : "none";
  p.badge.style.display = has ? "block" : "none";
  if (p.dim) p.dim.style.display = "none"; // 有图且尺寸有效时在下方分支重新点亮
  if (!has) {
    p.big.dataset.gid = "";
    p.big.removeAttribute("src");
    p.empty.textContent = "执行后显示图像";
    if (p.saveBtn) p.saveBtn.style.display = "none";
    if (p.autoChip) p.autoChip.style.display = "none";
    return;
  }
  const idx = Math.max(0, Math.min(total - 1, st.index));
  st.index = idx;
  const it = st.items[idx];
  if (it && it.pv === 0) {
    // 大图源已失效（无 _p，output 里那份也已被删）：明确提示，不留空白破图
    p.big.dataset.gid = "";
    p.big.removeAttribute("src");
    p.big.style.display = "none";
    p.empty.style.display = "flex";
    p.empty.textContent = "原文件不存在（output 里的文件已被删除）· 可点「清理失效」移除该条目";
    p.badge.textContent = `${idx + 1}/${total} · 已失效`;
    p.badge.style.display = "block";
    if (p.saveBtn) p.saveBtn.style.display = "none";
    if (p.autoChip) {
      p.autoChip.style.display = widgetValue(p.node, "save_to_disk", false) ? "block" : "none";
    }
    return;
  }
  if (it) {
    if (p.empty.textContent !== "执行后显示图像") p.empty.textContent = "执行后显示图像";
    // 同 gid 且 src 未丢失时跳过（浏览器有 immutable 缓存，重复设值无网络开销）；
    // 但 Vue 重建 img 后 src 为空、dataset.gid 也丢失，必须重设
    const expected = viewURL(it.gid, "preview");
    if (p.big.dataset.gid !== it.gid || p.big.getAttribute("src") !== expected) {
      p.big.dataset.gid = it.gid;
      p.big.src = expected;
    }
    // 达到本节点上限时提示可调大（history_max 为高级参数；后端按该值截断抽屉）
    // 注：badge 是 pointer-events:none，tooltip 只能挂到 stage 上才生效
    const cap = capOf(p.node);
    const full = cap > 0 && total >= cap;
    const savedTxt = savedLabel(it);
    p.badge.textContent = (full ? `${idx + 1}/${total} · 已满` : `${idx + 1}/${total}`)
      + (savedTxt ? " · " + savedTxt : "");
    p.stage.title = full ? `已达本节点上限 ${cap} 张，可在高级参数 history_max 调大` : "";
    // 左下角像素尺寸：恒用后端记录的原图宽高（预览图是 1024 缩放版，不能读 img 实际尺寸）
    if (p.dim) {
      const w = Number(it.w), h = Number(it.h);
      if (w > 0 && h > 0) {
        p.dim.textContent = `${w}×${h}`;
        p.dim.style.display = "block";
      }
    }
    updateSaveButton(p, it);
  }
}

// 已保存格式（判重口径 = 像素 + 格式）：后端按格式下发 it.sf；旧数据只有 sv 时按 png 兜底
function savedFormats(it) {
  if (Array.isArray(it?.sf)) return it.sf.filter((f) => typeof f === "string");
  return it?.sv ? ["png"] : [];
}

// 保存配置的唯一来源：整合节点读自己的 widget；旧预览节点没有这些控件 → 用固定默认。
// 按钮文案（已保存/补存 xxx）、右键项、POST 请求体全部经它取值，保证三处口径一致。
function saveCfgOf(node) {
  return isSaveNode(node) ? collectSaveCfg(node) : PREVIEW_SAVE_CFG;
}

// 当前开关涉及哪些格式：与后端 wanted_formats 同口径（save_png + extra_format）
function wantedFormats(node) {
  const cfg = saveCfgOf(node);
  const out = [];
  if (cfg.save_png) out.push("png");
  const extra = String(cfg.extra_format || "");
  if (extra.startsWith("JPEG")) out.push("jpg");
  else if (extra.startsWith("WEBP")) out.push("webp");
  return out;
}

function missingFormats(node, it) {
  const have = savedFormats(it);
  return wantedFormats(node).filter((f) => !have.includes(f));
}

function savedLabel(it) {
  const sf = savedFormats(it);
  return sf.length ? `已存 ${sf.join("/")}` : "";
}

// 一键保存按钮 / 自动保存角标：按钮两个节点都有（旧预览节点按固定默认配置保存），
// 角标只属于整合节点。状态以后端 sf/sp 为准，按格式区分。
function updateSaveButton(p, it) {
  if (!p.saveBtn || !p.autoChip) return;
  const have = savedFormats(it);
  const missing = missingFormats(p.node, it);
  const hasFullRes = hasFull(it);
  const saving = savingGids.has(it.gid);
  // 补存来源与后端 _save_cached_gid_locked 同口径：_f → output 已存 PNG → _p 预览图。
  // 能以预览图渲染出来的图（pv !== 0）就一定可保存，只是画质降到 1024。
  const renderable = it.pv !== 0;
  const canSave = hasFullRes || have.includes("png") || renderable;
  const previewOnly = canSave && !hasFullRes && !have.includes("png");
  const allSaved = have.length > 0 && missing.length === 0;
  p.saveBtn.style.display = "block";
  p.saveBtn.classList.toggle("saved", have.length > 0);
  // 连点防护：点击后立即进入「保存中…」并禁用，直到后端返回
  p.saveBtn.textContent = saving ? "保存中…" : (allSaved ? "已保存"
    : (have.length ? `补存 ${missing.join("/")}` : "保存这张"));
  p.saveBtn.dataset.gid = it.gid;
  p.saveBtn.disabled = saving || (!allSaved && !canSave);
  if (saving) {
    p.saveBtn.title = "正在写入 output…";
  } else if (allSaved) {
    // 存过 PNG 的图缓存侧不再留原图（自动保存时从一开始就不写）→ 只说明来源，不说“已清理”
    p.saveBtn.title = `已保存到 output：${it.sp || "（清单里有记录）"}（${have.join("/")}）`
      + "；点击在资源管理器定位"
      + (hasFullRes ? "" : "；缓存侧未留原图，补存其它格式直接读 output 里的 PNG");
  } else if (!canSave) {
    p.saveBtn.title = "原文件不存在（缓存原图、output 里那份、预览图都没有）；请重新生成";
  } else {
    p.saveBtn.title = `按本节点保存设置写入 output：将写 ${missing.join("/")}`
      + (have.length ? `（已有 ${have.join("/")}）` : "")
      + (hasFullRes ? ""
        : (previewOnly ? "；将使用 1024 预览图，画质低于原图"
          : "；原图取自 output 里已保存的 PNG"));
  }
  // 自动保存角标只属于整合节点（旧预览节点没有 save_to_disk 控件）
  p.autoChip.style.display = isSaveNode(p.node) && widgetValue(p.node, "save_to_disk", false)
    ? "block" : "none";
}

function widgetValue(node, name, def) {
  const w = node?.widgets?.find((x) => x?.name === name);
  return w ? w.value : def;
}

// —— 渲染：全量（大图 + 缩略图条 + 操作栏）——
// Vue Nodes 2.0 可能重建 widget 内部 DOM（实测：stage/root 保留，img 被替换），
// 导致 p.big 等引用指向已移除的旧元素。render 前统一刷新为当前文档中的元素。
function render(p) {
  const big = p.stage.querySelector("img");
  if (big && big !== p.big) p.big = big;
  const empty = p.stage.querySelector(".od-icp-empty");
  if (empty && empty !== p.empty) p.empty = empty;
  const badge = p.stage.querySelector(".od-icp-badge");
  if (badge && badge !== p.badge) p.badge = badge;
  const dim = p.stage.querySelector(".od-icp-dim");
  if (dim && dim !== p.dim) p.dim = dim;
  const saveBtn = p.stage.querySelector(".od-icp-save");
  if (saveBtn && saveBtn !== p.saveBtn) p.saveBtn = saveBtn;
  const autoChip = p.stage.querySelector(".od-icp-auto");
  if (autoChip && autoChip !== p.autoChip) p.autoChip = autoChip;
  renderBig(p);
  renderThumbs(p);
  renderPager(p);
}

// —— 只更新缩略图选中描边（同页内点选时避免整条重建造成闪烁）——
function markSelected(p) {
  for (const el of p.thumbs.children) {
    el.classList.toggle("on", Number(el.dataset.idx) === p.state.index);
  }
}

// —— 渲染：缩略图条（只渲染当前页；页内按 index 升序 = 左新右旧）——
function renderThumbs(p) {
  const st = p.state;
  p.thumbs.textContent = "";
  const total = st.items.length;
  if (!total) return;
  const start = st.page * st.perPage;
  const end = Math.min(total, start + st.perPage);
  for (let i = start; i < end; i++) {
    const it = st.items[i];
    const box = document.createElement("div");
    box.className = "od-icp-thumb";
    box.dataset.idx = String(i);
    box.title = `第 ${i + 1} 张（${it.w}×${it.h}）· 点击显示大图`;
    if (i === st.index) box.classList.add("on");
    const im = document.createElement("img");
    im.src = viewURL(it.gid, "thumb");
    im.loading = "lazy";
    im.draggable = false;
    // 竞态兜底：拉完清单到图片真正加载之间该组可能刚被全局池淘汰（后端 404），
    // 直接摘掉这一格，避免留下一个空白破图格（下一次 executed/list 刷新会补全列表）
    im.addEventListener("error", () => {
      if (it.pv === 0) { im.style.display = "none"; return; } // 失效条目保留格子，由角标提示
      box.remove();
    });
    box.appendChild(im);
    if (it.pv === 0) {
      box.classList.add("broken");
      const bad = document.createElement("span");
      bad.className = "od-icp-bad";
      bad.textContent = "失效";
      box.appendChild(bad);
      box.title = "原文件不存在（output 里的文件已被删除）· 可点「清理失效」移除";
    }
    const sf = savedFormats(it);
    if (sf.length) {
      const mark = document.createElement("span");
      mark.className = "od-icp-sv";
      // 只标格式与路径：自动保存 PNG 时缓存侧本来就不写原图，不能说成“原图已清理”
      mark.title = `已存 ${sf.join("/")}：${it.sp || ""}`;
      box.appendChild(mark);
      box.title += ` · 已存 ${sf.join("/")}`;
    }
    box.addEventListener("pointerdown", (ev) => ev.stopPropagation());
    box.addEventListener("contextmenu", (ev) => openContextMenu(p, ev, it));
    box.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (it.pv === 0) {
        // 明确提示，不弹栈也不静默；仍允许选中，由大图区显示「原文件不存在」
        flashInfo(p, "原文件不存在：该条目的 output 文件已被删除，可点「清理失效」移除");
      }
      const np = pageOfIndex(i, st.perPage);
      st.index = i;
      if (np === st.page) {
        // 同页点选：只换大图与描边，不重建缩略图（避免重载闪烁）
        renderBig(p);
        markSelected(p);
        renderPager(p);
      } else {
        st.page = np;
        render(p);
      }
    });
    p.thumbs.appendChild(box);
  }
}

// —— 渲染：操作栏状态 ——
function renderPager(p) {
  const st = p.state;
  const total = st.items.length;
  const pages = pageCount(st);
  const noItems = total === 0;
  p.pageLabel.textContent = `${st.page + 1}/${pages}`;
  p.btnNewest.disabled = noItems || st.page === 0;
  p.btnPrevPage.disabled = noItems || st.page <= 0;
  p.btnNextPage.disabled = noItems || st.page >= pages - 1;
  p.btnOldest.disabled = noItems || st.page >= pages - 1;
  p.btnPrevImg.disabled = noItems || st.index <= 0; // 上一张 = 更新
  p.btnNextImg.disabled = noItems || st.index >= total - 1; // 下一张 = 更旧
  p.btnClear.disabled = noItems;
  // 「清理未引用」只对整合节点显示（旧预览节点保持原样；清空按钮语义不同，不混用）
  if (p.btnCleanup) p.btnCleanup.style.display = isSaveNode(p.node) ? "" : "none";
  if (p.btnBroken) {
    p.btnBroken.style.display = isSaveNode(p.node) ? "" : "none";
    // 失效条目只来自整合节点（大图源在 output），没有失效项时置灰避免误点
    const broken = st.items.filter((x) => x && x.pv === 0).length;
    p.btnBroken.disabled = !broken;
    p.btnBroken.textContent = broken ? `清理失效(${broken})` : "清理失效";
    p.btnBroken.title = broken
      ? `本节点有 ${broken} 个失效条目，点击后确认再清理（含缩略图）`
      : "没有失效条目（大图源均可用）";
  }
}

// —— 视图状态同步入口：替换条目列表（新图/加载恢复/清空共用）——
function setItems(node, items, keepIndex) {
  const p = node._odIcp;
  if (!p) return;
  const st = p.state;
  st.items = Array.isArray(items) ? items : [];
  st.perPage = calcPerPage(p);
  if (!keepIndex) {
    st.index = 0; // 最新在前 → 0 = 最新一张
    st.page = 0;
  } else if (st.items.length) {
    st.index = Math.max(0, Math.min(st.items.length - 1, st.index));
    st.page = pageOfIndex(st.index, st.perPage);
  } else {
    st.index = 0;
    st.page = 0;
  }
  render(p);
}

// —— 翻页：同步把大图切到该页（页内 index 最小者 = 该页最新一张）——
function gotoPage(p, page) {
  const st = p.state;
  const pages = pageCount(st);
  st.page = Math.max(0, Math.min(pages - 1, page));
  if (st.items.length) {
    const start = st.page * st.perPage;
    st.index = Math.min(st.items.length - 1, start);
  }
  render(p);
}

// —— 单图导航（跨页自动翻页）——
function gotoIndex(p, index) {
  const st = p.state;
  if (!st.items.length) return;
  st.index = Math.max(0, Math.min(st.items.length - 1, index));
  st.page = pageOfIndex(st.index, st.perPage);
  render(p);
}

// —— 右键菜单：打开 / 复制 / 保存（对齐原生预览节点；DOM 层自制，双引擎通用）——
// DOM widget 覆盖层会吃掉右键事件，画布级 getExtraMenuOptions 在图像区不触发（同 image_compare 的教训）。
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

async function fetchBlob(id, kind) {
  const r = await fetch(viewURL(id, kind || "preview"));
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
function flashInfo(p, msg) {
  const el = document.createElement("div");
  el.textContent = msg;
  el.style.cssText =
    "position:absolute;left:6px;top:6px;padding:2px 8px;border-radius:3px;" +
    "background:rgba(12,12,16,.85);color:#cfcfd6;font-size:11px;z-index:5;pointer-events:none;";
  p.stage.appendChild(el);
  setTimeout(() => el.remove(), 1600);
}

// 原图是否可用：f=完整模式永久原图；tf=轻量模式会话级临时原图（官方 temp，重启即清）
function hasFull(it) {
  return !!(it.f || it.tf);
}

function openImage(it) {
  // f/tf → 全分辨率原图 PNG；否则 1024px 预览图
  window.open(viewURL(it.gid, hasFull(it) ? "full" : "preview"), "_blank");
}
async function copyImage(p, it) {
  try {
    // 优先原图像素；无原图降级为预览图（剪贴板本身不携带 PNG 元数据）
    const png = await toPngBlob(await fetchBlob(it.gid, hasFull(it) ? "full" : "preview"));
    await navigator.clipboard.write([new ClipboardItem({ "image/png": png })]);
    flashInfo(p, hasFull(it) ? "已复制原图到剪贴板" : "已复制预览图");
  } catch (e) {
    alert(`复制失败：${e.message}`);
  }
}
// fmt: png=全分辨率原图（含工作流元数据）/ jpg=原图即时转码（含 CivitAI 参数串）/
//      preview=预览图兜底（原图已失效时，如重启后轻量模式历史）
async function saveImage(p, it, fmt) {
  try {
    // JPG 转码画质：整合节点按自己的 quality 控件；旧预览节点没有该控件 → 固定 90
    const quality = isSaveNode(p.node) ? Math.round(Number(widgetValue(p.node, "quality", 85))) : 90;
    const r = await fetch(downloadURL(it.gid, fmt, quality));
    if (!r.ok) {
      // 缓存原图、output 已存文件、预览图三处都拿不到源时后端回 404 —— 给明确提示，不静默
      throw new Error(r.status === 404
        ? "源文件不存在（缓存原图、output 里那份、预览图都取不到）"
        : `HTTP ${r.status}`);
    }
    const blob = await r.blob();
    // 后端用 X-0DAYE-Source 标明来源（full=缓存原图 / saved=output 里已存那份 /
    // preview=1024 预览图），X-0DAYE-Ext 给出实际字节的扩展名 ——
    // fmt=png 落到 _p 兜底那档时文件本体可能是 jpg，扩展名必须按真实类型给。
    const source = String(r.headers.get("x-0daye-source") || "").toLowerCase();
    const ext = String(r.headers.get("x-0daye-ext") || fmt || "png").toLowerCase();
    const fromPreview = source === "preview";
    const up = ext.toUpperCase();
    let msg;
    if (fromPreview) {
      msg = `已下载${up}（1024 预览图，画质低于原图）`;
    } else if (source === "saved") {
      // output 里那份是保存节点写的：是否含 workflow 取决于当时的保存设置，不替它承诺
      msg = `已下载${up}（output 里已保存的那份）`;
    } else if (ext === "png") {
      msg = "已下载 PNG 原图（含工作流元数据）";
    } else {
      msg = `已下载${up}（原图即时转码，含 CivitAI 参数串）`;
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `0DAYE_cache_${it.gid}${fromPreview ? "_preview" : ""}.${ext}`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 3000);
    flashInfo(p, msg);
  } catch (e) {
    alert(`下载失败：${e.message}`);
  }
}
// —— 一键保存到 output（仅整合节点）——
// 直接读取节点当前 widget 值发给后端：前缀/子目录、格式、画质、元数据/工作流嵌入、
// 脱敏与各类兜底 ID 全部沿用保存节点的规则；后端不接受任何路径字段。
function collectSaveCfg(node) {
  const w = (name, def) => widgetValue(node, name, def);
  const n = (name, def) => {
    const v = Number(w(name, def));
    return Number.isFinite(v) ? v : def;
  };
  return {
    prefix: String(w("filename_prefix", "0DAYE/cache_save")),
    save_png: !!w("save_png", true),
    extra_format: String(w("extra_format", "JPEG")),
    quality: n("quality", 85),
    mode: String(w("mode", "CivitAI 元数据")),
    embed_parameters: !!w("embed_parameters", true),
    embed_lora: !!w("embed_lora", true),
    embed_workflow: !!w("embed_workflow", false),
    save_workflow_json: !!w("save_workflow_json", false),
    sanitize: !!w("sanitize", true),
    positive_node_id: n("positive_node_id", -1),
    negative_node_id: n("negative_node_id", -1),
    sampler_node_id: n("sampler_node_id", -1),
    seed_override: n("seed_override", -1),
    steps_override: n("steps_override", -1),
    model_node_id: n("model_node_id", -1),
    lora_node_id: n("lora_node_id", -1),
    lora_override: String(w("lora_override", "")),
  };
}

async function saveToOutput(p, it) {
  if (!it?.gid || savingGids.has(it.gid)) return;
  savingGids.add(it.gid);
  render(p); // 立即进入「保存中…」并禁用，连点不会发第二个请求
  const payload = { id: it.gid, ...saveCfgOf(p.node) };
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/image_cache/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d?.ok) {
      const err = d?.error || String(r.status);
      if (err === "full_missing") {
        alert("保存失败：缓存原图、output 里那份文件、预览图都取不到源；"
          + "请重新生成后再保存。");
      } else if (err === "invalid_prefix") {
        alert("保存失败：filename_prefix 含非法路径（不能是绝对路径 / 不能含 ..）");
      } else if (err === "no_format") {
        alert("保存失败：save_png 关 且 附带格式=不保存，没有可写的格式");
      } else {
        alert(`保存失败：${err}`);
      }
      return;
    }
    // 后端按「像素 + 格式」记账：只回写本次涉及的格式状态
    if (Array.isArray(d.formats) && d.formats.length) {
      it.sf = d.formats;
      it.sv = 1;
    }
    if (Array.isArray(d.files) && d.files.length) it.sp = d.files[0];
    if (d.already) {
      flashInfo(p, `已保存：${it.sp || ""}（${savedFormats(it).join("/")}）`);
    } else if (Array.isArray(d.wrote) && d.wrote.length) {
      flashInfo(p, `已保存到 output/${d.wrote[0]}`
        + (d.wrote.length > 1 ? ` 等 ${d.wrote.length} 个文件` : "")
        + (d.src === "preview" ? "（使用 1024 预览图，画质低于原图）" : ""));
    } else {
      flashInfo(p, d.src === "preview" ? "已保存（使用 1024 预览图，画质低于原图）" : "已保存");
    }
    // 只有该像素已存过 PNG 时后端才清理缓存侧 _f/_tf：只存 JPG/WEBP 时原图仍在
    if (savedFormats(it).includes("png")) {
      delete it.f;
      delete it.tf;
    }
  } catch (e) {
    alert(`保存失败：${e.message}`);
  } finally {
    savingGids.delete(it.gid);
    render(p);
  }
}

// 复制文本到剪贴板（远程访问时资源管理器无法弹出 → 回退复制路径）。
// navigator.clipboard 在非安全上下文/旧内核可能不可用，故保留 textarea + execCommand 兜底。
async function copyText(text) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (_) {}
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  } catch (_) {
    return false;
  }
}

// 「查看已保存位置」：在资源管理器里定位并选中已保存到 output 的文件。
// 任何失败都有可见反馈；文件被手删时给出提示并允许按当前设置重新保存；
// 服务端无法调起文件管理器（远程访问等）→ 复制绝对路径到剪贴板。
async function revealSaved(p, it) {
  if (!it?.sp) {
    alert("这条记录缺少已保存路径（可能来自旧版本账本），请重新保存一次后再查看。");
    return;
  }
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/image_cache/reveal_saved", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: it.sp }),
    });
    const d = await r.json().catch(() => ({}));
    if (d?.ok) {
      flashInfo(p, `已在资源管理器定位：output/${it.sp}`);
      return;
    }
    const err = d?.error || String(r.status);
    if (err === "not_found") {
      if (confirm(`已保存文件不存在：\noutput/${it.sp}\n\n是否按当前保存设置重新保存这张图？`)) {
        // 后端 saved_formats 会摘除失效账目；若原图已清理则明确提示无法重存
        it.sv = 0;
        delete it.sf;
        delete it.sp;
        await saveToOutput(p, it);
      } else {
        refreshItems(p.node); // 取消也刷新一次：让「已保存」标记与账本/磁盘实际状态一致
      }
      return;
    }
    if (err === "reveal_failed") {
      const abs = d?.path || it.sp;
      const copied = await copyText(abs);
      alert(copied
        ? `无法打开资源管理器（可能是远程访问）。已复制路径到剪贴板：\n${abs}`
        : `无法打开资源管理器（可能是远程访问）。已保存路径：\n${abs}`);
      return;
    }
    alert(`打开已保存位置失败：${err}`);
  } catch (e) {
    alert(`打开已保存位置失败：${e.message}`);
  }
}


// 清理未引用缓存（仅整合节点）：先 dry-run 拿预计数量，确认后才真正删除；
// 后端只删不被任何抽屉引用、且原图已保存或已失效的组，绝不碰 output。
async function cleanupUnreferenced(p) {
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/image_cache/cleanup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry: true }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d?.ok) throw new Error(d?.error || String(r.status));
    const count = Number(d.count) || 0;
    if (!count) {
      flashInfo(p, "没有可清理的缓存");
      return;
    }
    const ok = window.confirm(
      `预计清理 ${count} 组缓存（缩略图/预览/原图）。\n`
      + "只清理未被任何抽屉引用，且原图已保存或已失效的组；不会删除 output 已保存文件。\n"
      + "确定继续？");
    if (!ok) return;
    const r2 = await app.api.fetchApi("/comfy_0DAYE/image_cache/cleanup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry: false }),
    });
    const d2 = await r2.json().catch(() => ({}));
    if (!r2.ok || !d2?.ok) throw new Error(d2?.error || String(r2.status));
    flashInfo(p, `已清理 ${Number(d2.count) || 0} 组缓存`);
    refreshItems(p.node);
  } catch (e) {
    alert(`清理失败：${e.message}`);
  }
}


// 清理本节点的失效条目：大图源（output 里那份）已被删除的条目。
// 先 dry-run 拿数量并确认，确认后才真删；绝不自动静默清理。
async function cleanupBroken(p) {
  const key = Number(p.node?.id ?? -1);
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/image_cache/cleanup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry: true, mode: "broken", key }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d?.ok) throw new Error(d?.error || String(r.status));
    const count = Number(d.count) || 0;
    if (!count) {
      flashInfo(p, "没有失效条目");
      return;
    }
    const ok = window.confirm(
      `预计清理 ${count} 个失效条目（大图源已不存在，含其缩略图）。\n`
      + "只从本节点删除这些条目，不会删除 output 里的其它文件，也不会动其它节点的条目。\n"
      + "确定继续？");
    if (!ok) return;
    const r2 = await app.api.fetchApi("/comfy_0DAYE/image_cache/cleanup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry: false, mode: "broken", key }),
    });
    const d2 = await r2.json().catch(() => ({}));
    if (!r2.ok || !d2?.ok) throw new Error(d2?.error || String(r2.status));
    flashInfo(p, `已清理 ${Number(d2.count) || 0} 个失效条目`);
    refreshItems(p.node);
  } catch (e) {
    alert(`清理失效条目失败：${e.message}`);
  }
}


// 打开文件管理器并定位选中该缓存文件（优先全分辨率原图，无则降级为预览图）
async function revealImage(it) {
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/image_cache/reveal", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: it.gid, kind: hasFull(it) ? "full" : "preview" }),
    });
    if (!r.ok) throw new Error(String(r.status));
  } catch (e) {
    alert(`打开图片路径失败：${e.message}`);
  }
}

// it：右键命中的条目（大图当前张或某张缩略图）；无图时不拦截，保留默认行为
function openContextMenu(p, ev, it) {
  if (!it) return;
  ev.preventDefault();
  ev.stopPropagation();
  closeContextMenu();
  const menu = document.createElement("div");
  menu.className = "od-icp-ctx";
  const addItem = (label, fn, title) => {
    const el = document.createElement("div");
    el.className = "od-icp-ctx-item";
    el.textContent = label;
    if (title) el.title = title;
    el.addEventListener("click", () => {
      closeContextMenu();
      fn();
    });
    menu.appendChild(el);
  };
  // 纯状态说明（不可点击）：用于「无可用源」这类没有对应动作的场合
  const addNote = (label) => {
    const el = document.createElement("div");
    el.className = "od-icp-ctx-item note";
    el.textContent = label;
    menu.appendChild(el);
  };
  // 失效态唯一判据 = 三处源是否都缺（后端 preview_source 为 None → it.pv === 0），
  // 不看 sf：账本里可能还留着已存格式，但文件已被删，此时任何下载项都会 404。
  if (it.pv === 0) {
    addNote("原文件不存在（缓存原图与 output 文件均已缺失）");
    addItem("清理失效", () => cleanupBroken(p));
    document.body.appendChild(menu);
    ctxMenuEl = menu;
    const r0 = menu.getBoundingClientRect();
    menu.style.left = `${Math.min(ev.clientX, window.innerWidth - r0.width - 4)}px`;
    menu.style.top = `${Math.min(ev.clientY, window.innerHeight - r0.height - 4)}px`;
    document.addEventListener("pointerdown", onCtxOutside, true);
    document.addEventListener("keydown", onCtxEscape, true);
    return;
  }
  addItem("打开图像", () => openImage(it));
  addItem("复制图像", () => copyImage(p, it));
  if (hasFull(it)) {
    // 缓存优先：任意模式有原图（完整=永久 _f；轻量=temp 临时原图）→ 两种格式都可存，
    // 完全走原来的缓存路径，行为与之前一致。文案区分：这一组是浏览器另存，不写 output。
    addItem("下载 PNG（浏览器另存）", () => saveImage(p, it, "png"),
      "浏览器下载全分辨率 PNG 原图到本机（不写入 output）");
    addItem("下载 JPG（浏览器另存）", () => saveImage(p, it, "jpg"),
      "浏览器下载 JPG 原图（不写入 output）");
  } else {
    // 缓存无 _f 时才 output 兜底（自动保存开时缓存侧不写 _f）；
    // 与下载路由同一口径：凡能渲染出来的图（pv !== 0）都能下载，最后回退 _p 预览图
    const sf = savedFormats(it);
    const canPng = sf.includes("png");
    const canJpg = sf.includes("jpg") || sf.includes("png");
    const renderable = it.pv !== 0;
    if (canPng) addItem("下载 PNG（浏览器另存）", () => saveImage(p, it, "png"),
      "浏览器下载全分辨率 PNG 原图到本机（不写入 output）");
    if (canJpg) addItem("下载 JPG（浏览器另存）", () => saveImage(p, it, "jpg"),
      "浏览器下载 JPG 原图（不写入 output）");
    if (!canPng && !canJpg) {
      if (renderable) {
        addItem("下载 PNG（1024 预览图，画质低于原图）", () => saveImage(p, it, "png"),
          "浏览器下载当前预览图（不写入 output；画质低于原图）");
        addItem("下载 JPG（1024 预览图，画质低于原图）", () => saveImage(p, it, "jpg"),
          "浏览器下载当前预览图（不写入 output；画质低于原图）");
      } else {
        // 确实无源：明确提示，不静默（与「保存这张」按钮的禁用条件一致）
        addItem("保存图像（无可用源）",
          () => flashInfo(p, "原文件不存在：缓存原图、output 里那份、预览图都取不到，无法下载"));
      }
    }
  }
  // 两个节点都给「写入 output」入口：大图右上角按钮只作用于当前大图，右键可作用于任意缩略图。
  // 当前格式全存过 → 资源管理器定位；缺格式 → 走保存/补写（旧预览节点按固定默认配置）。
  // 不再把「查看已保存位置」接到保存流程上（那只会再走一次判重，用户看不到任何动作）。
  const missing = missingFormats(p.node, it);
  if (savedFormats(it).length && missing.length === 0) {
    addItem("查看已保存位置", () => revealSaved(p, it),
      "在资源管理器里定位 output 中那份已保存文件（不重新保存）");
  } else {
    addItem(missing.length && savedFormats(it).length
      ? `补存 ${missing.join("/")} 到输出目录`
      : "保存到输出目录（写入 output）", () => saveToOutput(p, it),
    "按本节点的保存设置写进 output 并记账（与浏览器下载不同）");
  }
  addItem("打开图片路径", () => revealImage(it));
  document.body.appendChild(menu);
  ctxMenuEl = menu;
  // 视口内钳位（先显示再量尺寸）
  const r = menu.getBoundingClientRect();
  menu.style.left = `${Math.min(ev.clientX, window.innerWidth - r.width - 4)}px`;
  menu.style.top = `${Math.min(ev.clientY, window.innerHeight - r.height - 4)}px`;
  document.addEventListener("pointerdown", onCtxOutside, true);
  document.addEventListener("keydown", onCtxEscape, true);
}

// —— 面板 root 尺寸 ——
// 高度：Vue 清内联（交给 grid 拉伸），旧版 height:100%（布局层分配）。
// 宽度（2026-10-25 横向穿出修复）：旧版 canvas 只给 widget element 设 left/top、不设宽，
// absolute 元素 shrink-to-fit → root 被缩略图条 min-content（每页数量×60px）撑宽、向右穿出节点框；
// 且 calcPerPage 读撑宽后的 clientWidth → perPage 越算越多 → 恶性循环。这里按节点宽显式钉住
// （widget 区 = 节点宽 − 左右各 15px 内缩），随 onResize 同步；Vue 下由布局层约束，不钉。
const SIDE_PAD = 15;
function applyRootH(p) {
  p.root.style.flex = "";
  if (p.pageHidden) return; // 分页隐藏：不参与宽度钉定（恢复时由 setPreviewPanelHidden 重刷）
  const vue = isVueNodes();
  p.root.style.height = vue ? "" : "100%";
  if (!vue) {
    const w = p.node?.size?.[0];
    if (w > 0) {
      const px = Math.max(120, w - SIDE_PAD * 2);
      if (p._lastW !== px) { p._lastW = px; p.root.style.width = px + "px"; } // 同值不写，防每帧触发重排
    }
  } else if (p._lastW != null) {
    p._lastW = null; p.root.style.width = "";
  }
}

// —— 交互绑定 ——
function bindEvents(node, p) {
  const st = p.state;
  // 大图右上角「保存这张」（两个节点都有；旧预览节点用固定默认配置）；
  // 已保存时只提示路径，不再请求
  if (p.saveBtn) {
    p.saveBtn.addEventListener("pointerdown", (ev) => ev.stopPropagation());
    p.saveBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const it = st.items[st.index];
      if (!it) return;
      if (savedFormats(it).length && missingFormats(p.node, it).length === 0) {
        revealSaved(p, it); // 当前开关的格式都已存：资源管理器定位（失败有提示/剪贴板兜底）
        return;
      }
      saveToOutput(p, it);
    });
  }
  if (p.btnCleanup) {
    p.btnCleanup.addEventListener("click", (ev) => {
      ev.preventDefault();
      cleanupUnreferenced(p);
    });
  }
  if (p.btnBroken) {
    p.btnBroken.addEventListener("click", (ev) => {
      ev.preventDefault();
      cleanupBroken(p);
    });
  }
  // 大图区/缩略图右键 → 自定义菜单；其余区域（操作栏）拦截默认菜单避免打断操作
  p.stage.addEventListener("contextmenu", (ev) => {
    const it = st.items[st.index];
    if (it) openContextMenu(p, ev, it);
    else { ev.preventDefault(); ev.stopPropagation(); } // 无图：不弹菜单也不放给浏览器
  });
  p.root.addEventListener("contextmenu", (ev) => {
    if (ev.target.closest(".od-icp-thumb")) return; // 缩略图自己的 contextmenu 已处理
    if (ev.target.closest(".od-icp-stage")) return; // 大图区已处理
    ev.preventDefault();
    ev.stopPropagation();
  });
  p.btnNewest.addEventListener("click", (ev) => {
    ev.stopPropagation();
    gotoPage(p, 0);
  });
  p.btnOldest.addEventListener("click", (ev) => {
    ev.stopPropagation();
    gotoPage(p, pageCount(st) - 1);
  });
  p.btnPrevPage.addEventListener("click", (ev) => {
    ev.stopPropagation();
    gotoPage(p, st.page - 1);
  });
  p.btnNextPage.addEventListener("click", (ev) => {
    ev.stopPropagation();
    gotoPage(p, st.page + 1);
  });
  p.btnPrevImg.addEventListener("click", (ev) => {
    ev.stopPropagation();
    gotoIndex(p, st.index - 1); // 更新
  });
  p.btnNextImg.addEventListener("click", (ev) => {
    ev.stopPropagation();
    gotoIndex(p, st.index + 1); // 更旧
  });
  p.btnClear.addEventListener("click", (ev) => {
    ev.stopPropagation();
    clearHistory(node);
  });
  // 节点尺寸变化 → 每页容量实时增减（拖边框/缩放均触发）；
  // 同时检测高度：空间不足时放开大图区最小高（tiny），内容裁在节点框内——
  // 旧版界面手动拖小节点时 widget 区域可小于 TOTAL_MIN，不降级会让内容穿插到框外
  if (typeof ResizeObserver === "function") {
    p.obs = new ResizeObserver(() => {
      const np = calcPerPage(p);
      if (np !== st.perPage) {
        st.perPage = np;
        st.page = pageOfIndex(st.index, np); // 保持大图仍可见（页号随容量重算）
        render(p);
      }
      const tiny = p.root.clientHeight > 0
        && p.root.clientHeight < TOTAL_MIN + GAP; // < 内容实际最小高 → 放开 stage min-height 防溢出
      if (tiny !== p.root.classList.contains("tiny")) p.root.classList.toggle("tiny", tiny);
    });
    p.obs.observe(p.root);
  }
}

// —— 拉取本节点抽屉索引（加载工作流/重启后面板直接恢复，无需先执行）——
function keyOf(node) {
  const kw = node.widgets?.find((w) => w.name === "history_key");
  const n = kw ? Number(kw.value) : -1;
  return Number.isFinite(n) ? n : -1;
}

// 本节点历史上限（后端 history_max，默认 100；读不到就按默认值判断「已满」）
function capOf(node) {
  const kw = node?.widgets?.find((w) => w.name === "history_max");
  const n = kw ? Number(kw.value) : NaN;
  return Number.isFinite(n) && n >= 1 ? n : 100;
}

function autoAssignKey(node) {
  const kw = node.widgets?.find((w) => w.name === "history_key");
  if (kw && (kw.value === -1 || kw.value === "-1")) kw.value = node.id;
}

async function refreshItems(node) {
  const p = node._odIcp;
  if (!p) return;
  try {
    const r = await app.api.fetchApi(
      `/comfy_0DAYE/image_cache/list?key=${encodeURIComponent(keyOf(node))}`);
    if (!r.ok) return;
    const d = await r.json();
    if (Array.isArray(d?.items)) setItems(node, d.items, false);
  } catch (_) {}
}

async function clearHistory(node) {
  const p = node._odIcp;
  if (!p) return;
  if (!window.confirm("确定清空本节点的历史记录吗？\n（只清除本节点列表，缓存文件按全局容量自动淘汰）")) return;
  const key = keyOf(node);
  try {
    const r = await app.api.fetchApi("/comfy_0DAYE/image_cache/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }),
    });
    if (!r.ok) throw new Error(String(r.status));
    setItems(node, [], false);
  } catch (_) {
    alert("清空失败，请查看控制台日志");
  }
}

// —— 标签分页（仅整合节点；旧预览节点零影响）——
function currentTab(node) {
  return node?.properties?.odTab === TAB_SAVE ? TAB_SAVE : TAB_PREVIEW;
}

function tabWidgets(node) {
  return (node?.widgets || []).filter(
    (w) => w && typeof w.name === "string" && !TAB_DOM_NAMES.has(w.name));
}

// 被连线控件（含拖动转换成输入的 widget）跨页常显，避免连线端点被隐藏
function widgetHasLink(node, w) {
  if (w?.link != null) return true;
  const inp = (node?.inputs || []).find((i) => i?.name === w?.name);
  return inp?.link != null;
}

function setTabWidgetHidden(node, w, hidden) {
  const map = node._odTabVis || (node._odTabVis = new Map());
  if (!map.has(w)) {
    const s = w?._visibility?.surfaces || {};
    map.set(w, {
      canvas: s.canvas ?? "shown",
      vueNode: s.vueNode ?? "shown",
      panel: s.panel ?? "shown",
    });
  }
  const vis = w._visibility || (w._visibility = {});
  vis.surfaces = vis.surfaces || {};
  if (hidden) {
    vis.surfaces.canvas = "never";
    vis.surfaces.vueNode = "never";
    vis.surfaces.panel = "never";
    node._odTabHidden?.add(w);
  } else {
    const o = map.get(w);
    vis.surfaces.canvas = o.canvas;
    vis.surfaces.vueNode = o.vueNode;
    vis.surfaces.panel = o.panel;
    node._odTabHidden?.delete(w);
  }
}

function setPreviewPanelHidden(node, p, hidden) {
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
    // Vue 下 DOM 可能被卸载重建：恢复时重刷 root 样式并重渲染
    applyRootH(p);
    render(p);
  }
  node.graph?.setDirtyCanvas?.(true, true);
}

function applyTabPage(node, page) {
  if (!isSaveNode(node)) return;
  const tab = page === TAB_SAVE ? TAB_SAVE : TAB_PREVIEW;
  node.properties = node.properties || {};
  node.properties.odTab = tab;
  node._odTabHidden = node._odTabHidden || new Set();
  const saveSet = new Set(SAVE_PAGE_WIDGETS);
  for (const w of tabWidgets(node)) {
    // images 是必需输入，两页常显；其余按所属页隐藏；被连线控件跨页常显
    let hidden;
    if (w.name === "images") hidden = false;
    else if (tab === TAB_SAVE) hidden = !saveSet.has(w.name);
    else hidden = saveSet.has(w.name);
    setTabWidgetHidden(node, w, hidden && !widgetHasLink(node, w));
  }
  const p = node._odIcp;
  if (p) setPreviewPanelHidden(node, p, tab !== TAB_PREVIEW);
  // 前缀助手面板：只切 display / 布局高，不 setSize（尺寸由本文件统一负责）
  try { node._odPx?.setHidden?.(tab !== TAB_SAVE); } catch (_) {}
  node._odTabs?.renderButtons?.();
  assertTabVisible(node); // 防 syncVisibilityFromOptions 按原始 options 把它打回 advanced
  node.graph?.setDirtyCanvas?.(true, true);
}

// 每页高度记在 properties.odTabH（随工作流保存）：preview / save 各记一份，互不影响。
// 程序化 setSize 用 _odTabProg 计数屏蔽（同步回调 + 下一拍异步回调都挡）；
// 指针按下期间不写（拖拽中不写），松手由 settleAfterGesture 写当前页真实高度。
function recordPageHeight(node, tab, height) {
  // node.size 在新版 litegraph 可能是 Float32Array，不能只用 Array.isArray 判断
  const raw = Number.isFinite(Number(height))
    ? Number(height)
    : Number(node.size?.[1] ?? 0);
  const h = Math.round(raw || 0);
  if (!h) return;
  node.properties = node.properties || {};
  const m = node.properties.odTabH || (node.properties.odTabH = {});
  m[tab] = h;
}

// 节点 body 的最小高（不含标题）：computeSize([宽, 0]) 的竖向分量 = 8 + Σ(可见行最小高 + 行距) + 6。
// 可见行由 isWidgetRowVisible 过滤（隐藏/折叠的高级控件不算），弹性面板只贡献自己的 minHeight。
// 旧画布不能拿“当前高度 - freeWidgetSpace”，因为 freeWidgetSpace 是上一帧 arrange 的旧值，
// 拖高当帧会误把新高度当内容高。预览页下限钳制（clampPreviewMin）用它当最小高。
function bodyMinH(node) {
  try {
    const out = node.computeSize?.([Math.max(1, Number(node.size?.[0]) || DEFAULT_W), 0]);
    return Math.max(1, Math.round(Number(out?.[1]) || 0));
  } catch (_) {
    return 0;
  }
}

// 预览页当前生效的面板内容最小高：紧凑态（.od-icp.tiny，缩略图 32 + 操作栏 22）取 70，
// 正常态（缩略图 64 + 操作栏 30）取 110。两态大图区最小高都是 0，预算只保缩略图条 + 操作栏。
// 依据是 root 上真实生效的 class，因此“发布给引擎的最小行高”与“CSS 实际需要的行高”永远同源。
// 旧画布另加 20：DOM widget 元素高 = 行高 − margin×2（BaseDOMWidgetImpl.DEFAULT_MARGIN = 10，
// DomWidgets.vue 的 updateWidgets 实挖）；本面板没传 margin:0（标签条传了），不补这 20px
// 缩到最小就会正好被裁掉 20px（缩略图条或操作栏被切一半）。Vue 的 grid 行不吃 margin。
const OLD_CANVAS_MARGIN = 20;
function previewContentMin(node) {
  const root = node?._odIcp?.root;
  const base = root?.classList?.contains("tiny") ? TINY_CONTENT : MIN_CONTENT;
  return isVueNodes() ? base : base + OLD_CANVAS_MARGIN;
}

// 预览页下限钳制：只抬不压（拖大照旧填满/留白，由用户自由决定），目标 = body 最小高，
// 保证缩到最小后缩略图条与操作栏仍完整可见。只作用于预览页（保存页不做任何钳制）。
function clampPreviewMin(node) {
  if (!isSaveNode(node) || currentTab(node) !== TAB_PREVIEW) return;
  if (odPointerDown) return; // 拖动中不干预：松手后由 settleAfterGesture() 补下限
  if (node._odClampBusy) return;
  const target = bodyMinH(node);
  if (!target) return;
  const cur = Math.round(Number(node.size?.[1]) || 0);
  if (cur >= target - SETTLE_PX) return; // 只钳下限且带迟滞，绝不把用户拖大的尺寸压回去
  const w = Math.max(1, Math.round(Number(node.size?.[0]) || DEFAULT_W));
  node._odClampBusy = true;
  node._odTabProg = (Number(node._odTabProg) || 0) + 1;
  try {
    node.setSize([w, target]);
    node._odLastH = Math.round(Number(node.size?.[1]) || 0);
    node.graph?.setDirtyCanvas?.(true, true);
  } catch (_) {
  } finally {
    setTimeout(() => {
      node._odClampBusy = false;
      node._odTabProg = Math.max(0, (Number(node._odTabProg) || 0) - 1);
    }, 0);
  }
}

// 手势结束后的统一校正：拖动过程中完全不干预，松手这里做一次。
// 预览页先补下限，再把“当前页真实高度”写进 odTabH 对应 key（两页各自独立记忆）。
function settleAfterGesture() {
  for (const n of app.graph?._nodes ?? []) {
    if (!isSaveNode(n)) continue;
    try {
      const tab = currentTab(n);
      if (tab === TAB_PREVIEW) clampPreviewMin(n); // 只抬下限；保存页不钳制
      recordPageHeight(n, tab, n.size?.[1]);
    } catch (_) {}
  }
}

function computePageTarget(node, tab) {
  // 预览页才有下限（标签条 + 缩略图条 + 操作栏），保存页不做任何上下限钳制
  const floor = tab === TAB_PREVIEW ? bodyMinH(node) : 0;
  // 目标页有记录就用记录（保存页记录多少用多少；预览页低于下限时取下限）
  const remembered = Math.round(Number(node.properties?.odTabH?.[tab]) || 0);
  if (remembered > 0) return Math.max(remembered, floor);
  // 无记录：用 computeSize 初值
  let computed = 0;
  try { computed = Math.round(Number((node.computeSize?.() || [])[1]) || 0); } catch (_) {}
  if (tab !== TAB_PREVIEW) return computed || DEFAULT_H_SAVE;
  // 预览页的弹性格子 computeSize 只给 MIN_CONTENT（大图区 0），用默认高兜底
  return Math.max(computed, floor, DEFAULT_H_SAVE);
}

// 同步完成：应用可见性 → computeSize → 一次 setSize（中间不 await / 不 setTimeout）
function applyPageSize(node, tab) {
  const w = Math.max(1, Math.round(Number(node.size?.[0]) || DEFAULT_W));
  const target = computePageTarget(node, tab);
  if (!target) return;
  node._odTabProg = (Number(node._odTabProg) || 0) + 1;
  try {
    if (Math.round(Number(node.size?.[1]) || 0) !== target) node.setSize([w, target]);
  } finally {
    // 记下程序化落定后的真实高度：后续每帧兜底不会把它当用户拖拽再记一次
    node._odLastH = Math.round(Number(node.size?.[1]) || 0);
    setTimeout(() => {
      node._odTabProg = Math.max(0, (Number(node._odTabProg) || 0) - 1);
    }, 0);
  }
}

function setTab(node, page) {
  if (!isSaveNode(node)) return;
  const next = page === TAB_SAVE ? TAB_SAVE : TAB_PREVIEW;
  const cur = currentTab(node);
  // 点当前页：完全幂等，不重新可见性/不 setSize（否则会把刚拖好的尺寸按旧记录还原）
  if (next === cur) {
    node._odTabs?.renderButtons?.();
    return;
  }
  recordPageHeight(node, cur); // 离开前用当前真实高度落账
  applyTabPage(node, next);
  applyPageSize(node, next);
  node.graph?.setDirtyCanvas?.(true, true);
}

// 标签条永远可见：Nodes 2.0 会按 options 重算可见性（deriveWidgetSurfaces 优先读 options.surfaces），
// 这里把三面钉成 shown/shown/never 并把 advanced 归零，且在每次页面应用/加载/引擎切换后重新断言。
// 不写 options.hidden / widget.hidden，不动 serialize，保证 widgets_values 槽位不变。
function assertTabVisible(node) {
  const w = node?._odTabs?.widget;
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
  vis.suppression = vis.suppression || { byExtension: false, byConnection: false };
  vis.suppression.byExtension = false;
}

function createTabsWidget(node) {
  const bar = document.createElement("div");
  bar.className = "od-tabs";
  const mk = (page, label) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.dataset.page = page;
    const stop = (ev) => ev.stopPropagation();
    b.addEventListener("pointerdown", stop);
    b.addEventListener("mousedown", stop);
    b.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation(); // 不触发节点选中/拖动，也不做滚轮/键盘切换
      setTab(node, page);
    });
    return b;
  };
  const bPrev = mk(TAB_PREVIEW, "预览");
  const bSave = mk(TAB_SAVE, "保存参数设置");
  bar.append(bPrev, bSave);

  const widget = node.addDOMWidget("0daye_tabs", "tabs", bar, {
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
  // 标签条固定在最前（serialize:false，不占 widgets_values 槽位）
  const arr = node.widgets || [];
  const idx = arr.indexOf(widget);
  if (idx > 0) {
    arr.splice(idx, 1);
    arr.splice(0, 0, widget);
  }

  const api = {
    widget,
    renderButtons() {
      const cur = currentTab(node);
      bPrev.classList.toggle("on", cur === TAB_PREVIEW);
      bSave.classList.toggle("on", cur === TAB_SAVE);
    },
    syncPanels() {
      applyTabPage(node, currentTab(node));
    },
    init(restore) {
      assertTabVisible(node);
      if (restore) recordPageHeight(node, currentTab(node));
      applyTabPage(node, currentTab(node));
      applyPageSize(node, currentTab(node));
    },
    replay() {
      assertTabVisible(node);
      const tab = currentTab(node);
      applyTabPage(node, tab);
      try { node._odPx?.applyRoot?.(); } catch (_) {}
      try { if (node._odIcp) { applyRootH(node._odIcp); render(node._odIcp); } } catch (_) {}
      applyPageSize(node, tab);
      node.graph?.setDirtyCanvas?.(true, true);
    },
  };
  node._odTabs = api;
  assertTabVisible(node);
  api.renderButtons();
  return widget;
}

function attachCache(node) {
  if (node._odIcp) {
    applyRootH(node._odIcp);
    return;
  }
  const p = makeDom();
  p.state = { items: [], index: 0, page: 0, perPage: 6 };
  p.node = node; // applyRootH 宽度同步要用
  node._odIcp = p;
  // 整合节点：标签条固定在最前（先建，保证 node.widgets[0]）
  if (isSaveNode(node)) createTabsWidget(node);
  // 拖节点边框 → onResize → 重钉 root 宽度（旧版 canvas 不设 widget 宽，防穿出）
  if (!p.resizeHooked) {
    p.resizeHooked = true;
    const prevResize = node.onResize;
    node.onResize = function (size) {
      const r = prevResize?.apply(this, arguments);
      try {
        applyRootH(p);
        // 用户拖拽缩放 → 记入当前页高度。
        // 关键修复：优先用回调参数 size（LiteGraph 拖拽时 node.size 可能尚未落定），
        // 否则会记录旧高度，点标签时按旧值把节点还原。
        // 程序化切页 setSize 期间 _odTabProg > 0，同步/异步回调都不记。
        if (isSaveNode(node) && !(Number(node._odTabProg) || 0)) {
          // 两页都记账，但拖拽中不写（松手后由 settleAfterGesture 写当前页真实高度）
          // LiteGraph 的 onResize(size) 可能是数组或 Float32Array；能读到就用回调值
          const h = Number.isFinite(Number(size?.[1])) ? Number(size[1]) : undefined;
          node._odLastH = Math.round(Number(node.size?.[1]) || 0);
          const tab = currentTab(node);
          if (tab === TAB_PREVIEW) {
            // 预览页只钳下限：拖到小于“标签条 + 当前态缩略图条/操作栏预算”时抬回最小高，
            // 否则底行会被 body 的 overflow 裁掉；拖动中只记账不干预。
            const floor = bodyMinH(node);
            if (!odPointerDown) recordPageHeight(node, tab, h);
            if (h && h < floor - SETTLE_PX) clampPreviewMin(node);
          } else if (!odPointerDown) {
            // 保存页：不钳制、不测量，只按用户拖到的高度记账
            recordPageHeight(node, tab, h);
          }
        }
      } catch (_) {}
      return r;
    };
    // 兜底：部分版本 resize 拖拽不走 onResize，onDrawForeground 每帧校验（同值不写，零开销）
    const prevDF = node.onDrawForeground;
    node.onDrawForeground = function () {
      try {
        if (!isVueNodes()) applyRootH(p);
        // 兜底：部分版本 resize 拖拽不走 onResize，onDrawForeground 每帧校验（同值不写，零开销）。
        // 拖拽中（odPointerDown）一律不写，交给松手后的 settleAfterGesture。
        if (isSaveNode(node) && !odPointerDown && !(Number(node._odTabProg) || 0)) {
          const h = Math.round(Number(node.size?.[1]) || 0);
          if (h && h !== node._odLastH) {
            node._odLastH = h;
            const tab = currentTab(node);
            if (tab === TAB_PREVIEW) {
              // 预览页：低于下限（含 Vue 侧不回 onResize 的外部缩小）抬回最小高，再按生效高度记账
              const floor = bodyMinH(node);
              recordPageHeight(node, tab, h);
              if (h < floor - SETTLE_PX) clampPreviewMin(node);
            } else {
              recordPageHeight(node, tab, h);
            }
          }
        }
      } catch (_) {}
      return prevDF?.apply(this, arguments);
    };
  }
  const widget = node.addDOMWidget("0daye_imagecache", "imagecache", p.root, {
    serialize: false,
    hideOnZoom: false,
    // 旧画布：DOM widget 行最小高按当前态预算动态给（紧凑 70 / 正常 110）
    getMinHeight: () => previewContentMin(node),
  });
  p.widget = widget;
  // 弹性布局（同 image_compare）：只给 minHeight，把节点富余高度全交给大图区。
  // 注意（2026-10-24 拖拽错位修复）：minHeight 必须用“当前态内容预算”而不是 TOTAL_MIN——
  // TOTAL_MIN 含 160px 大图最小高，旧版 _arrangeWidgets 里 distributeSpace 返回 minSize=TOTAL_MIN 时，
  // 用户拖小到 < TOTAL_MIN 会触发「总高超 body 高 → setSize 撑回」的循环，节点跳动、看起来错位。
  // 改成两态预算（紧凑 70 / 正常 110，大图区都是 0）后最小高只保底缩略图条 + 操作栏，
  // 再叠加 onResize/onDrawForeground 的下限钳制，就不会有撑回循环。
  Object.defineProperty(widget, "computeLayoutSize", {
    configurable: true,
    get() {
      // Nodes 2.0：不设 maxHeight，节点富余高度全部给大图区；隐藏由 _visibility 负责。
      // minHeight 每次调用现取（紧凑态切换后引擎下一次 measure 就能拿到新下限）。
      return () => ({ minHeight: previewContentMin(node), minWidth: 1 });
    },
    set() {},
  });
  // 不定义 computeSize：Vue 分支交给 computeLayoutSize/可见性决定，避免固定高把图像钉死
  applyRootH(p);
  bindEvents(node, p);
  render(p);
}

app.registerExtension({
  name: "0DAYE.ImageCachePreview.Panel",

  // 执行完成：不直接信任事件里的 items——节点命中执行缓存时是回放旧快照，
  // 期间可能已被全局池淘汰/清空，回放会让前端拿到已删除的 gid（裂图）。
  // 改为拉取后端抽屉的权威清单（最新在前）。
  setup() {
    app.api.addEventListener("executed", (e) => {
      try {
        const id = e.detail?.node ?? e.detail?.display_node;
        const n = app.graph?.getNodeById?.(id);
        if (!n || (!NODE_NAMES.has(n.comfyClass) && !NODE_NAMES.has(n.type))) return;
        if (!e.detail?.output?.items) return; // 非本节点产出的 ui（如纯输入节点）
        refreshItems(n);
      } catch (_) {}
    });
    // 引擎现场切换（不刷新页面）：重放当前页（可见性 + 面板样式 + 尺寸）
    onEngineSwitch(() => {
      for (const n of app.graph?._nodes ?? []) {
        if (!isSaveNode(n)) continue;
        try { n._odTabs?.replay?.(); } catch (_) {}
      }
    });

    // —— 拖拽手势：整个按下→抬起期间不钳制，抬起后统一校正一次 ——
    // 监听 window（capture）而不是 resize 手柄：两引擎手柄实现不同（旧画布是 canvas 命中、
    // Nodes 2.0 是 DOM 角标），用「指针是否按下」判定最稳，也不会漏掉 Vue 的 pointercapture。
    window.addEventListener("pointerdown", () => { odPointerDown = true; }, true);
    const endGesture = () => {
      if (!odPointerDown) return;
      odPointerDown = false;
      // 引擎通常在 up 事件里才落定最终尺寸，等一拍再量
      setTimeout(settleAfterGesture, 0);
    };
    window.addEventListener("pointerup", endGesture, true);
    window.addEventListener("pointercancel", endGesture, true);
    // 兜底：万一漏掉 up（在窗口外松手又没触发 blur），下一次“无按键移动”就当手势已结束
    window.addEventListener("pointermove", (e) => {
      if (odPointerDown && e.buttons === 0) endGesture();
    }, true);
    window.addEventListener("blur", endGesture); // 拖到窗口外松手/失焦也要收尾
  },

  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (!NODE_NAMES.has(nodeData.name)) return;

    const onNodeCreated = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function () {
      const r = onNodeCreated?.apply(this, arguments);
      try {
        attachCache(this);
        autoAssignKey(this);
        applyAdvancedFallback(this); // advanced 折叠兜底（幂等）
        installCollapseFit(this); // Vue 折叠时高度收缩（幂等）
        // 整合节点：save_to_disk 开关切换后即时刷新「自动保存：开」角标
        if (isSaveNode(this)) {
          const prevWC = this.onWidgetChanged;
          this.onWidgetChanged = function (name) {
            const rr = prevWC?.apply(this, arguments);
            try {
              if (name === "save_to_disk" && this._odIcp) render(this._odIcp);
            } catch (_) {}
            return rr;
          };
        }
        // 新建默认尺寸（新前端 onNodeCreated 时 size=[0,0]，延迟一帧设置）
        const h = isSaveNode(this) ? DEFAULT_H_SAVE : DEFAULT_H;
        setTimeout(() => {
          if (this._odConfigured) return; // 工作流加载节点保留保存尺寸
          try { this.setSize([DEFAULT_W, h]); } catch (_) {}
          try { this._odTabs?.init?.(); } catch (_) {}
        }, 0);
      } catch (_) {}
      return r;
    };

    // LiteGraph.createNode 构造期 node.id 还是 -1 → onAdded 分配真实 id 后补写 key 并拉历史
    const origOnAdded = nodeType.prototype.onAdded;
    nodeType.prototype.onAdded = function () {
      const ra = origOnAdded?.apply(this, arguments);
      try {
        autoAssignKey(this);
        applyAdvancedFallback(this); // 双保险（onAdded 时机更稳）
        installCollapseFit(this);
        if (this._odIcp) applyRootH(this._odIcp);
        try { this._odTabs?.syncPanels?.(); } catch (_) {}
        try { assertTabVisible(this); } catch (_) {}
        refreshItems(this);
      } catch (_) {}
      return ra;
    };

    // 加载工作流：widget 值（含 history_key）已就位后再拉一次历史
    const origConfigure = nodeType.prototype.configure;
    nodeType.prototype.configure = function () {
      this._odConfigured = true;
      const rc = origConfigure?.apply(this, arguments);
      try {
        autoAssignKey(this);
        applyAdvancedFallback(this);
        installCollapseFit(this);
        if (this._odIcp) applyRootH(this._odIcp);
        refreshItems(this);
        // 工作流加载：widget 值就位后再落页面与尺寸（老工作流无 odTab → 预览页）
        setTimeout(() => { try { this._odTabs?.init?.(true); } catch (_) {} }, 0);
      } catch (_) {}
      return rc;
    };
  },
});
