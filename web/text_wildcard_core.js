// 通配符节点的纯逻辑（无 DOM、无 ComfyUI 依赖）—— 便于离线单测，勿在此文件引入 app.js。
// 面板 web/text_wildcard.js 只负责取控件值 + 写 DOM，文本拼装与判定都走这里。

// state_key 归属判定：
//   cur   当前控件值；owner 上次为哪个节点写的（node.properties.odWcStateKey）；nodeId 本节点 id
// 返回 { value, owner, changed, reason? } —— reason 仅用于调试：
//   auto=值无效/未填 → 用本节点 id；copy=复制粘贴出来的旧值 → 换成本节点 id；adopt=老工作流补归属标记
export function decideStateKey({ cur, owner, nodeId } = {}) {
  const id = Number(nodeId);
  const c = Number(cur);
  const o = Number(owner);
  const isAuto = cur === -1 || cur === "-1" || !Number.isFinite(c) || c < 0;
  if (isAuto) return { value: id, owner: id, changed: true, reason: "auto" };
  // 复制/粘贴：值仍是原节点的自动值（owner == 值），但本实例已换 id
  if (Number.isFinite(o) && o === c && o !== id) {
    return { value: id, owner: id, changed: true, reason: "copy" };
  }
  // 老工作流没有归属记录：值等于自己 id（即自动分配的）就补标记，值不动
  if (!Number.isFinite(o) && c === id) return { value: cur, owner: id, changed: false, reason: "adopt" };
  return { value: cur, owner: Number.isFinite(o) ? o : null, changed: false };
}

function dash(v) {
  return v === undefined || v === null || v === "" ? "-" : v;
}

// 状态行拼装：返回 { lines, warn }（warn=true 时面板用告警色）
export function buildStatusLines(f = {}) {
  const lines = [];
  lines.push(`词库：${f.dir || "（未选）"} / ${f.file || "（整个目录）"}`);
  lines.push([`行数 ${dash(f.lines)}`, `文件 ${dash(f.files)}`].join(" ｜ "));
  lines.push(`结构组合数 ${f.combo ?? "统计中…"}（未去重） ｜ 本批 ${f.batch ?? 1}`);
  const cursor = f.cursor != null ? `游标 ${f.cursor}` : "游标 -";
  const lm = f.loraMode || "不使用";
  lines.push(`${cursor} ｜ LoRA ${lm === "不使用" ? "关" : (f.loraText || lm)}`);
  if (f.last) lines.push(`最近：${f.last}`);
  if (f.batchProgress) lines.push(f.batchProgress);
  const warns = [];
  for (const w of [f.warn, f.notice, f.decWarn, f.oneBatch, f.keyConflict, f.missingRoots, f.batchMeta]) {
    if (w) warns.push(String(w));
  }
  for (const w of warns) lines.push(`⚠ ${w}`);
  return { lines, warn: warns.length > 0 };
}

// 「生成控制」控件名（ComfyUI 前端为带 control_after_generate 的输入自动加的 combo）
export const CTRL_WIDGET = "control_after_generate";

// 取值方式的全部可选值（顺序与 schema 一致；面板只按这里判定，避免各处硬编码）
export const PICK_MODES = ["随机", "顺序", "固定", "全部(批量)", "逐行推进"];

// combo 值归一：数字下标（有些前端把 combo 值存成 index）、全角括号、多余空格、
// 旧工作流里的写法，都统一成 options 里真正的那一项；认不出就回落 fallback。
export function normalizeComboValue(raw, options, fallback = "") {
  const opts = Array.isArray(options) ? options.filter((x) => typeof x === "string") : [];
  const canon = (s) => String(s == null ? "" : s)
    .replace(/（/g, "(").replace(/）/g, ")")
    .replace(/\s+/g, "")
    .toLowerCase();
  if (typeof raw === "number" && Number.isInteger(raw) && opts[raw] != null) return opts[raw];
  const str = raw == null ? "" : String(raw);
  if (opts.includes(str)) return str;
  const c = canon(str);
  const hit = opts.find((o) => canon(o) === c);
  if (hit) return hit;
  if (/^\d+$/.test(str) && opts[Number(str)] != null) return opts[Number(str)];
  return fallback || str;
}

// 守卫提示统一格式：当前是 X、需要 Y、去 Z 改 —— 让用户能照着做，而不是「仅批量模式」这种暗语
export function guardText({ current, expected, where, extra } = {}) {
  const cur = current === undefined || current === null || current === "" ? "（未设置）" : String(current);
  let s = `当前是「${cur}」`;
  if (expected !== undefined && expected !== null && expected !== "") s += `，需要「${expected}」`;
  if (where) s += `——请${where}`;
  if (extra) s += `（${extra}）`;
  return s;
}

// 批次暂停相关：进度文案 / 按钮可用矩阵 / 三处确认文案（纯逻辑，Node 可直接测）
export function fmtClock(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return "";
  const d = new Date(n * 1000);      // 后端 time.time() 是秒
  const p = (x) => String(x).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

export function batchProgressText({ total, done, pending, running, paused, pausedAt } = {}) {
  const t = Number(total) || 0;
  const d = Array.isArray(done) ? done.length : (Number(done) || 0);
  const p = Number(pending) || 0;
  const r = Number(running) || 0;
  if (!t && !d && !p) return "";
  if (paused) return `本批 ${t}：完成 ${d} / 待跑 ${p} / 暂停中（${fmtClock(pausedAt) || "已暂停"}）`;
  return `本批 ${t}：完成 ${d} / 待跑 ${p}${r > 0 ? ` / 运行 ${r}` : ""}`;
}

export function batchButtonState({ hasBatch, paused, pending, running, busy } = {}) {
  const p = Number(pending) || 0;
  const isPaused = !!paused;
  const blocked = !!busy;
  return {
    pause: !!hasBatch && !isPaused && p > 0 && !blocked,
    resume: isPaused && !blocked,
    abandon: isPaused && !blocked,
    // 暂停期间：排队 / 停止 / 清理一律置灰（避免误动别的批次）
    queue: !isPaused && !blocked,
    stop: !isPaused && !blocked,
    waitInterrupt: !!hasBatch && !isPaused && p > 0 && !blocked,
  };
}

export function pauseConfirmText({ total, done, running, pending } = {}) {
  const t = Number(total) || 0;
  const d = Number(done) || 0;
  const r = Number(running) || 0;
  const p = Number(pending) || 0;
  const runningText = r > 0 ? `正在生成第 ${d + 1} 条` : "当前没有在跑的";
  return `本批共 ${t} 条：已完成 ${d} 条（不会重跑），${runningText}。`
    + `暂停会等这一条跑完，再把剩余 ${p} 条移出队列并保存快照。之后点「继续本批」接着跑。确定？`;
}

export function resumeConfirmText({ total, done, pending } = {}) {
  const t = Number(total) || 0;
  const d = Number(done) || 0;
  const p = Number(pending) || 0;
  return `将从第 ${d + 1} 条继续，共 ${p} 条待跑（原批 ${t} 条）。`
    + "按暂停时的内容原样重放，与你当时看到的提示词一致。确定？";
}

export function abandonConfirmText({ done, pending } = {}) {
  const d = Number(done) || 0;
  const p = Number(pending) || 0;
  return `将删除剩余 ${p} 条快照，已完成 ${d} 条不受影响。确定？`;
}

// 批量派发时给每条 prompt 分配种子：
//   randomize → 整批用一个随机基准、逐条 +1（保证 60 条各不相同，且可复现）
//   increment / decrement → 顺延；fixed → 全部相同（用户明确选固定时的预期）
// random 可注入（单测用固定序列）
export function planSeeds({ mode, seed, total, random } = {}) {
  const base = Number(seed) || 0;
  const n = Math.max(0, Math.floor(Number(total) || 0));
  const m = String(mode || "fixed").toLowerCase();
  const rnd = typeof random === "function" ? random : () => Math.floor(Math.random() * 2 ** 53);
  const seq = [];
  if (m === "randomize") {
    const b = Math.abs(Math.floor(Number(rnd()) || 0));
    for (let i = 0; i < n; i++) seq.push(b + i);
    return { seeds: seq, next: b };
  }
  if (m === "increment") {
    for (let i = 0; i < n; i++) seq.push(base + i);
    return { seeds: seq, next: base + n };
  }
  if (m === "decrement") {
    for (let i = 0; i < n; i++) seq.push(Math.max(0, base - i));
    return { seeds: seq, next: Math.max(0, base - n) };
  }
  for (let i = 0; i < n; i++) seq.push(base);
  return { seeds: seq, next: base };
}

// 状态键重复（只读提示）：同一张图里另有同类型节点用了同一个 state_key → 两者共用游标
export function keyConflictText(nodes, selfId, key) {
  const k = Number(key);
  if (!Number.isFinite(k) || k < 0) return "";
  const others = (nodes || []).filter((n) => n && n.id !== selfId && n.type === "TextWildcardProcessor");
  for (const n of others) {
    const w = (n.widgets || []).find((x) => x && x.name === "state_key");
    if (w && Number(w.value) === k) {
      return `状态键 ${k} 与节点 #${n.id} 重复：两个节点将共用同一份轮转游标`;
    }
  }
  return "";
}

// 全部(批量) 不走派发时：一次执行出 N 条，保存节点的提示词元数据只能对应第 1 条
export function batchMetaText(pickMode, dispatchMode, batch) {
  const n = Number(batch) || 0;
  if (pickMode !== "全部(批量)" || dispatchMode || n <= 1) return "";
  return `本批 ${n} 条在同一次执行里产出：保存节点的提示词元数据只记第 1 条，逐图元数据请用「批量排队」`;
}

// 全部(批量) 却只算出 1 条：模板非空但没有 __词库名__ 引用（空模板会自动引用所选词库，不算）
export function batchOneText({ pickMode, batch, lines } = {}) {
  if (pickMode !== "全部(批量)") return "";
  if ((Number(batch) || 0) > 1) return "";
  if ((Number(lines) || 0) <= 1) return "";
  return "模板里没有 __词库名__ 引用，本批只有 1 条：把 __文件名__ 写进模板，或把模板留空让节点直接引用所选词库";
}

// 选好「词库文件」后自动把 __文件名__ 填进模板（与 Impact 通配符节点的体验一致）：
//   只在「模板为空」或「模板仍是上次自动填的那一条」时动手；用户写的任何其它内容一律不动。
// 返回 { template, auto } 表示要改；返回 null 表示不需要动（auto 为空串 = 清掉上次自动填的）。
export function autoTemplateRef({ template, prevAuto, file, wholeDir = "（整个目录）" } = {}) {
  const tpl = template == null ? "" : String(template);
  const prev = typeof prevAuto === "string" ? prevAuto : "";
  const f = String(file || "").trim();
  if (!f || f === wholeDir) {
    // 切回「整个目录」：只清掉上次自动填的那一条，用户自己写的内容保持原样
    if (prev && tpl === prev) return { template: "", auto: "" };
    return null;
  }
  const key = f.replace(/\\/g, "/").replace(/^\/+/, "").replace(/\.(txt|wildcard)$/i, "");
  if (!key) return null;
  const ref = `__${key}__`;
  if (ref === tpl) return null;
  if (tpl !== "" && tpl !== prev) return null;   // 有用户内容 → 不覆盖
  return { template: ref, auto: ref };
}

// —— 标签分页（三页）——
// 机制复用 web/image_cache.js：DOM 标签栏 + 非当前页控件只改 `_visibility.surfaces`
// （绝不改 widget.hidden / 从 node.widgets 删除，序列化槽位与值都不动）+ 每页独立高度记忆。
export const PAGES = [
  { id: "main", label: "词库与取值",
    title: "第一页：提示词模板、词库目录/文件、取值方式、种子、最大任务数，以及下方状态与操作按钮" },
  { id: "lora", label: "LoRA",
    title: "第二页：LoRA 选择（目录/名称）、数量、权重模式与抖动、触发词拼接" },
  { id: "adv", label: "高级与派发",
    title: "第三页：递归深度、顺序作用域、批量来源、固定行号、状态键、CLIP 权重、派发序号与自动清理" },
];

// 页 → 控件名。必须覆盖 schema 的**全部**输入（漏掉的控件会一直显示、页与页之间就乱了）；
// control_after_generate 是前端为 seed 自动生成的「生成控制」组合框，也归第一页。
export const PAGE_WIDGETS = {
  main: ["template", "wildcard_dir", "wildcard_file", "pick_mode", "seed",
         "control_after_generate", "max_tasks"],
  lora: ["lora_mode", "lora_count", "lora_count_mode", "lora_count_min", "lora_count_max",
         "lora_dir", "lora_name", "lora_weight_mode", "lora_weight", "lora_weight_min",
         "lora_weight_max", "lora_weights", "lora_weight_jitter", "lora_trigger_switch",
         "lora_trigger_pos", "lora_trigger_layout", "lora_trigger_sep", "lora_trigger_text",
         "trigger_text", "lora_seed_offset"],
  adv: ["max_depth", "sequence_scope", "batch_source", "line_index", "state_key",
        "lora_clip_weight", "dispatch_index", "dispatch_cursor", "dispatch_mode",
        "auto_clean_stop", "auto_clean_error"],
};

// 当前页：只有记录的 id 合法才认，否则回到第一页（首次拖入 / 老工作流都没有 odWcTab）
export function currentPageId(properties) {
  const id = properties ? properties.odWcTab : "";
  return PAGE_WIDGETS[id] ? id : "main";
}

// 控件属于哪一页（返回 "" 表示未登记 → 保持常显，避免意外隐藏）
export function pageOfWidget(name) {
  for (const p of PAGES) {
    if (PAGE_WIDGETS[p.id].includes(name)) return p.id;
  }
  return "";
}

// 每页高度记忆的键（存在 node.properties.odWcTabH 这张表里）
export function pageHeightKey(pageId) {
  return PAGE_WIDGETS[pageId] ? pageId : "main";
}

// 切页后的目标高度：有记录用记录，但不低于当前可见控件的最小高（否则底部按钮/标签条被裁）
export function pageTargetH({ remembered, minH } = {}) {
  const m = Math.round(Number(minH) || 0);
  const r = Math.round(Number(remembered) || 0);
  if (r > 0) return Math.max(r, m);
  return m;
}

// 配置了但当前不存在的词库根（路径失效/被删）
export function missingRootsText(list) {
  const arr = Array.isArray(list) ? list.filter(Boolean) : [];
  if (!arr.length) return "";
  const names = arr.slice(0, 3).map((it) => (typeof it === "string" ? it : it.label || it.path || "?"));
  const more = arr.length > names.length ? ` 等 ${arr.length} 个` : "";
  return `词库根不存在：${names.join("、")}${more}`;
}

// 下拉选项合并：老工作流里存的旧键（用户/…、插件/…、已改名的根）不在新清单里时也要保留，
// 否则刷新清单会把值悄悄换成别的目录 —— 后端仍能解析旧键，但用户看到的是错的那一项。
export function mergeOptions(options, current) {
  const opts = Array.isArray(options) ? options.filter((x) => typeof x === "string") : [];
  const cur = typeof current === "string" ? current : "";
  if (!opts.length) return { values: cur ? [cur] : [], value: cur };
  if (cur && !opts.includes(cur)) return { values: opts.concat([cur]), value: cur };
  return { values: opts, value: opts.includes(cur) ? cur : opts[0] };
}
