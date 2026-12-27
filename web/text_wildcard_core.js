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
// ref     = 模板里第一个 __引用__（有就显示「引用：__x__」，代替已隐藏的词库目录/文件）
// tplNoRef= 模板写了内容但没有 __引用__（显示提示，而不是拿隐藏的词库目录充数）
export function buildStatusLines(f = {}) {
  const lines = [];
  if (f.ref) lines.push(`引用：__${f.ref}__`);
  else if (f.tplEmpty) lines.push("引用：（模板为空，用上面的「添加通配符」选一个词库）");
  else lines.push("引用：（模板里没有 __词库名__ 引用）");
  lines.push([`行数 ${dash(f.lines)}`, `文件 ${dash(f.files)}`].join(" ｜ "));
  lines.push(`结构组合数 ${f.combo ?? "统计中…"}（未去重） ｜ 本批 ${f.batch ?? 1}`);
  const cursor = f.cursor != null ? `游标 ${f.cursor}` : "游标 -";
  const lm = f.loraMode || "不使用";
  lines.push(`${cursor} ｜ LoRA ${lm === "不使用" ? "关" : (f.loraText || lm)}`);
  if (f.last) lines.push(`最近：${f.last}`);
  if (f.batchProgress) lines.push(f.batchProgress);
  const warns = [];
  for (const w of [f.warn, f.notice, f.decWarn, f.oneBatch, f.maxTasksIdle, f.keyConflict,
                   f.missingRoots, f.batchMeta]) {
    if (w) warns.push(String(w));
  }
  for (const w of warns) lines.push(`⚠ ${w}`);
  return { lines, warn: warns.length > 0 };
}

// 「生成控制」控件名（ComfyUI 前端为带 control_after_generate 的输入自动加的 combo）
export const CTRL_WIDGET = "control_after_generate";

// 取值方式的全部可选值（顺序与 schema 一致；面板只按这里判定，避免各处硬编码）
export const PICK_MODES = ["随机", "顺序", "固定", "全部(批量)", "逐行推进"];

// 新建节点的默认取值方式。必须与 text_wildcard.py 里 pick_mode 的 default 一致。
// 老工作流已保存的值照原样读，这里只负责「取不到值」时的回落，不会改写已存值。
export const DEFAULT_PICK_MODE = "全部(批量)";

// 取值方式的人话说明（面板常驻一行，不用悬停猜；顺序与逐行推进在后端等价）
export function pickModeHint(pickMode, { lineIndex } = {}) {
  const p = normalizeComboValue(pickMode, PICK_MODES, DEFAULT_PICK_MODE);
  if (p === "随机") return "取值方式：随机 —— 每次按种子从词库随机抽 1 行（同种子同结果）";
  if (p === "固定") {
    const n = Math.max(1, Math.floor(Number(lineIndex) || 1));
    return `取值方式：固定 —— 永远取第 ${n} 行（在「高级与派发」页改「固定序号」）`;
  }
  if (p === "顺序") return "取值方式：顺序 —— 每次取下一行并记住进度，重启接着来";
  if (p === "逐行推进") return "取值方式：逐行推进 —— 与「顺序」等价，每次只出 1 条并推进 1 行";
  if (p === "全部(批量)") return "取值方式：全部(批量) —— 一次出多条（按行/按组合，受「最大任务数」限制）";
  return "";
}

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

// 添加通配符：把路径（文件或目录）追加成 __路径__ + 分隔符，累加不覆盖。
// 目录与文件语法一致（__路径__），命中语义由后端区分。
export function appendWildcardRef(template, path, sep = ", ") {
  const t = template == null ? "" : String(template);
  const p = String(path == null ? "" : path).trim();
  if (!p) return t;
  return t + `__${p}__` + sep;
}

// 「添加通配符」下拉的选项（一棵树，目录与文件混在一起）：
//   首项空串占位（选完自动复位）；dirWhole=true 时目录追加「/（整个目录）」叶子（可点选 =
//   整个目录当词库：随机取一行、批量逐行），false 时目录只当分组标题、只能点具体文件。
// 「添加通配符」下拉的选项：空占位 + 每个目录一个 `<目录>/（整个目录）` 叶子 + 每个文件。
// 目录叶子固定提供（等于「整个目录当词库」：随机取一行、批量时逐行）；
// 目录名的树形分组由前端 combo 按 `/` 自动折叠，叶子才是可点选项。
export function buildAddOptions({ dirs = [], files = [], wholeDir = "（整个目录）" } = {}) {
  const out = [""];
  const ds = Array.isArray(dirs) ? dirs : [];
  const fs = Array.isArray(files) ? files : [];
  for (const d of ds) {
    const s = String(d == null ? "" : d).trim();
    if (s) out.push(`${s}/${wholeDir}`);
  }
  for (const f of fs) {
    const s = String(f == null ? "" : f).trim();
    if (s) out.push(s);
  }
  return out;
}

// 自定义 LoRA 列表（LoRA 模式=自定义列表）：解析与追加都是纯逻辑，前端只负责取控件值。
// 解析规则与引擎 wildcard_engine._parse_custom_loras 一致：
//   分隔符 , ， ; ； 换行；`名字:权重` 只有「尾部能当数字」才拆权重；
//   名字归一（反斜杠转正斜杠、去首尾斜杠、小写）后去重，保持书写顺序。
export const LORA_MODES = ["不使用", "固定", "目录随机", "目录批量", "目录轮转", "自定义列表"];
export const LORA_MODE_CUSTOM = "自定义列表";

function customLoraKey(s) {
  return String(s == null ? "" : s).replace(/\\/g, "/").replace(/^\/+|\/+$/g, "").toLowerCase();
}

export function parseCustomLoraList(text) {
  const out = [];
  const seen = new Set();
  for (const part of String(text == null ? "" : text).split(/[,，;；\r\n]+/)) {
    let s = part.trim();
    if (!s) continue;
    let weight = null;
    const m = /^([\s\S]*):\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)$/.exec(s);
    if (m && m[1].trim()) {
      weight = Number(m[2]);
      s = m[1].trim();
    }
    if (!s) continue;
    const key = customLoraKey(s);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    out.push({ name: s, weight });
  }
  return out;
}

// 下拉点选 → 追加进文本框（增量累积，不覆盖手写内容）。
// 返回 { text, added, reason, name }，reason: ""=已追加 / "empty"=空值 / "dup"=列表里已有。
// 追加形式 = 下拉里的原写法（相对 models/loras 的路径，保留 .safetensors 等扩展名），
// 与执行期 lora_names() 的写法完全一致；已有内容末尾若是分隔符就不再补分隔符。
export function appendCustomLora(text, name, sep = ", ") {
  const cur = String(text == null ? "" : text);
  const nm = String(name == null ? "" : name).trim();
  if (!nm) return { text: cur, added: false, reason: "empty", name: "" };
  const key = customLoraKey(nm);
  if (parseCustomLoraList(cur).some((it) => customLoraKey(it.name) === key)) {
    return { text: cur, added: false, reason: "dup", name: nm };
  }
  const body = cur.replace(/\s+$/, "");
  let next;
  if (!body) next = nm;
  else if (/[,，;；\n]$/.test(body)) next = body + nm;
  else next = body + sep + nm;
  return { text: next, added: true, reason: "", name: nm };
}

// 「添加到列表」下拉是否显示：只在 LoRA 模式=自定义列表 时有实际意义。
// 归一后比较（数字下标/全角括号/旧写法都能认），认不出按「不使用」→ 隐藏。
export function showLoraAdd(loraMode) {
  return normalizeComboValue(loraMode, LORA_MODES, "不使用") === LORA_MODE_CUSTOM;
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

// 全部(批量) 却只算出 1 条：模板里没有 __词库名__ 引用（或引用只有 1 行）。
// maxTasks=1 时 batch 恒为 1，是用户主动截断，不算「没引用」——传了 maxTasks 就据此放行，避免误报。
// hasRef：模板里有没有 __引用__（调用方知道就传；不传则退回旧判定 lines<=1）。
export function batchOneText({ pickMode, batch, lines, maxTasks, hasRef } = {}) {
  if (pickMode !== "全部(批量)") return "";
  const mt = Number(maxTasks);
  if (Number.isFinite(mt) && mt <= 1) return "";
  if ((Number(batch) || 0) > 1) return "";
  if (hasRef === true) return "";                       // 有引用却只 1 条 = 引用本身只有 1 行，不算没引用
  if (hasRef === undefined && (Number(lines) || 0) <= 1) return "";
  return "模板里没有 __词库名__ 引用，本批只有 1 条：用上面的「添加通配符」选一个词库，或直接写 __词库名__";
}

// 最大任务数在非批量模式下不生效：直接把「设了多少、为什么不生效、怎么改」说清楚
export function maxTasksIdleText({ pickMode, maxTasks } = {}) {
  if (pickMode === "全部(批量)") return "";
  const n = Number(maxTasks) || 0;
  if (n <= 1) return "";
  return `最大任务数 ${n} 在「${pickMode}」下不生效（这种取值方式每次只出 1 条）；`
    + "想一次出多条请把取值方式改成「全部(批量)」，或点面板「批量排队」逐条送执行";
}

// —— 标签分页（三页）——
// 机制复用 web/image_cache.js：DOM 标签栏 + 非当前页控件只改 `_visibility.surfaces`
// （绝不改 widget.hidden / 从 node.widgets 删除，序列化槽位与值都不动）+ 每页独立高度记忆。
// 数组顺序 = 标签栏显示顺序（main → adv → lora）；控件归属只看 PAGE_WIDGETS，与顺序无关。
export const PAGES = [
  { id: "main", label: "词库与取值",
    title: "第一页：提示词模板、添加通配符（目录树，含整个目录叶子）、取值方式、种子、最大任务数，以及下方状态与操作按钮" },
  { id: "adv", label: "高级与派发",
    title: "第二页：递归深度、顺序作用域、批量来源、固定行号、状态键、CLIP 权重、派发序号与自动清理" },
  { id: "lora", label: "LoRA",
    title: "第三页：LoRA 选择（目录/名称）、数量、权重模式与抖动、触发词拼接" },
];

// 页 → 控件名。必须覆盖 schema 的**全部**输入（漏掉的控件会一直显示、页与页之间就乱了）；
// control_after_generate 是前端为 seed 自动生成的「生成控制」组合框，也归第一页。
export const PAGE_WIDGETS = {
  main: ["template", "add_wildcard", "pick_mode", "seed",
         "control_after_generate", "max_tasks"],
  lora: ["lora_mode", "lora_count", "lora_count_mode", "lora_count_min", "lora_count_max",
         "lora_dir", "lora_name", "lora_custom", "lora_add", "lora_weight_mode",
         "lora_weight", "lora_weight_min", "lora_weight_max", "lora_weights",
         "lora_weight_jitter", "lora_trigger_switch",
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
