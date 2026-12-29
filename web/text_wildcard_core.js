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
  if (f.loraEnabled) lines.push(String(f.loraEnabled));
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

// —— 下拉逐级下钻 ——
// 两个下拉（添加通配符 / 选择 LoRA）都不再一次性铺全量清单，只给「当前层」：
//   空占位 → ↑ 返回上级（不在根时）→ ▸ 子目录（点了进下一层，不写值）
//   → <当前层>/（整个目录）（不在根时，点了按「整个目录」取值）→ 本层文件（点了按原语义取值）
// 选项值仍是完整相对路径，引擎与老工作流完全不受影响。
export const NAV_UP = "↑ 返回上级";
export const NAV_DIR_PREFIX = "▸ ";

function relNorm(s) {
  return String(s == null ? "" : s).replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
}

// 上一级目录键（"a/b" → "a"，"a" → ""）
export function parentDir(cwd) {
  const c = relNorm(cwd);
  const i = c.lastIndexOf("/");
  return i <= 0 ? "" : c.slice(0, i);
}

// 当前层选项：只列 cwd 的直接子目录 + 本层文件；cwd 非空时再给「↑ 返回上级」与「（整个目录）」
export function buildLevelOptions({ cwd = "", dirs = [], files = [], current = "",
                                    wholeDir = "（整个目录）", upText = NAV_UP,
                                    dirPrefix = NAV_DIR_PREFIX } = {}) {
  const at = relNorm(cwd);
  const prefix = at ? `${at}/` : "";
  const out = [""];
  if (at) out.push(upText);
  const seen = new Set();
  for (const raw of Array.isArray(dirs) ? dirs : []) {
    const d = relNorm(raw);
    if (!d || d === at || !d.startsWith(prefix)) continue;
    const rest = d.slice(prefix.length);
    if (!rest || rest.includes("/")) continue;      // 只列下一层
    const row = dirPrefix + d;
    if (seen.has(row)) continue;
    seen.add(row);
    out.push(row);
  }
  if (at) {
    const leaf = `${at}/${wholeDir}`;
    if (!seen.has(leaf)) {
      seen.add(leaf);
      out.push(leaf);
    }
  }
  for (const raw of Array.isArray(files) ? files : []) {
    const f = relNorm(raw);
    if (!f || f === at || !f.startsWith(prefix)) continue;
    if (f.slice(prefix.length).includes("/")) continue;   // 只列本层文件
    if (seen.has(f)) continue;
    seen.add(f);
    out.push(f);
  }
  // 当前值兜底：老工作流/手工改的值即使不在本层，也留在选项里（前端判「不可用」会拦住执行）
  const cur = current == null ? "" : String(current);
  if (cur && !out.includes(cur)) out.push(cur);
  return out;
}

// 下拉里点到的值是什么：{up:true}=返回上级；{dir:"a/b"}=进入该层；null=普通取值
export function navTarget(value, { upText = NAV_UP, dirPrefix = NAV_DIR_PREFIX } = {}) {
  const v = String(value == null ? "" : value);
  if (!v) return null;
  if (v === upText) return { up: true, dir: "" };
  if (v.startsWith(dirPrefix)) return { up: false, dir: relNorm(v.slice(dirPrefix.length)) };
  return null;
}

// 从文件全量清单反推所有父目录（逐级），供 LoRA 侧下钻使用
export function loraDirsFromNames(names = []) {
  const dirs = new Set();
  for (const raw of Array.isArray(names) ? names : []) {
    const s = relNorm(raw);
    if (!s) continue;
    const parts = s.split("/");
    for (let i = 1; i < parts.length; i++) dirs.add(parts.slice(0, i).join("/"));
  }
  return Array.from(dirs).sort();
}

// 清单签名（长度 + 逐字符滚动哈希）：用于「没变化就不重建选项」的判定
export function listSignature(list) {
  const arr = Array.isArray(list) ? list : [];
  let h = 5381;
  for (let i = 0; i < arr.length; i++) {
    const s = String(arr[i]);
    h = ((h * 33) ^ s.length) >>> 0;
    for (let j = 0; j < s.length; j++) h = ((h * 33) ^ s.charCodeAt(j)) >>> 0;
  }
  return `${arr.length}:${h.toString(36)}`;
}

// 签名一致 → 直接复用上一份数组对象（不触发前端下拉重渲染）；否则用新数组
export function reuseList({ prev = null, prevSig = "", next = null } = {}) {
  const values = Array.isArray(next) ? next : [];
  const sig = listSignature(values);
  if (Array.isArray(prev) && prevSig && sig === prevSig) return { values: prev, sig, reused: true };
  return { values, sig, reused: false };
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

// —— LoRA 共用一个下拉（替代旧的「LoRA 目录 / LoRA 名称 / 添加到列表」三个控件）——
// A 方案：不再一次性放全量文件，改为按当前层构建（见 buildLevelOptions）：
// 目录集合从全量文件清单反推（loraDirsFromNames），下钻只是换 cwd，不需要新接口。

// 点选一项 → 该干什么（纯逻辑，前端只负责把结果写回控件）。
// 返回 { kind, dir, file, notice }：
//   kind="append"  追加到 lora_custom（自定义列表）
//   kind="name"    写入 lora_name（固定）
//   kind="dir"     写入 lora_dir（目录随机/批量/轮转；点文件时取它所在目录）
//   kind="notice"  什么都不写，只提示（notice 非空）
//   kind="ignore"  空值/认不出的值
// 目录模式下「点文件→取其父目录」而不是「拒绝」：目录模式本来就只认目录，点文件时
// 用户显然是想用这个文件所在的目录，直接写进去能省一步、也不会出现「点了没反应」。
export function decideLoraPick({ loraMode, value, wholeDir = "（整个目录）", allDir = "（全部）" } = {}) {
  const raw = String(value == null ? "" : value).replace(/\\/g, "/").trim();
  if (!raw) return { kind: "ignore", dir: "", file: "", notice: "" };
  const suffix = "/" + wholeDir;
  const isDir = raw.endsWith(suffix);
  const path = isDir ? raw.slice(0, -suffix.length) : raw.replace(/^\/+/, "");
  const mode = normalizeComboValue(loraMode, LORA_MODES, "不使用");
  if (!path) return { kind: "ignore", dir: "", file: "", notice: "" };
  if (mode === LORA_MODE_CUSTOM) {
    return isDir
      ? { kind: "notice", dir: path, file: "", notice: "自定义列表请选具体文件（点目录不会追加）" }
      : { kind: "append", dir: "", file: path, notice: "" };
  }
  if (mode === "固定") {
    return isDir
      ? { kind: "notice", dir: path, file: "", notice: "固定模式请选具体文件（点目录不会写入）" }
      : { kind: "name", dir: "", file: path, notice: "" };
  }
  if (mode === "目录随机" || mode === "目录批量" || mode === "目录轮转") {
    if (isDir) return { kind: "dir", dir: path, file: "", notice: "" };
    const i = path.lastIndexOf("/");
    const dir = i > 0 ? path.slice(0, i) : allDir;
    return { kind: "dir", dir, file: path, notice: `已改用该文件所在目录：${dir}` };
  }
  return { kind: "notice", dir: "", file: "", notice: "当前 LoRA 模式=不使用，点选不会生效" };
}

// 切到某个 LoRA 模式后，这个下拉「点目录 / 点文件」分别会发生什么（给状态行/提示用）
// 逐级下钻后：「▸ 目录」一律是进入下一层（不写值），「（整个目录）」才是按目录取值。
export function loraPickHint(loraMode) {
  const mode = normalizeComboValue(loraMode, LORA_MODES, "不使用");
  if (mode === LORA_MODE_CUSTOM) return "自定义列表：点文件追加进列表，点「▸ 目录」进入下一层，「（整个目录）」只提示";
  if (mode === "固定") return "固定：点文件写入 LoRA 名称，点「▸ 目录」进入下一层";
  if (mode === "目录随机" || mode === "目录批量" || mode === "目录轮转") {
    return `${mode}：点「（整个目录）」或文件写入目录，点「▸ 目录」进入下一层`;
  }
  return "不使用：选择下拉暂不生效";
}

// 这些控件是「内部值」：由 lora_pick 树形下拉写入，LoRA 页不再直接展示（值照常提交给引擎）。
export const HIDDEN_WIDGETS = ["lora_dir", "lora_name"];

// —— 隐藏内部值的选项集合 ——
// 隐藏不等于不校验：ComfyUI 仍会拿控件值去比 options.values，值不在集合里就报「不可用」。
// 所以重建选项时一律「新清单 ∪ 当前值」：当前值永远留在集合里且保持选中，绝不回落到空。
function _normLoraPath(s) {
  return String(s == null ? "" : s).replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
}

// 值 → 清单里的同一条（斜杠/大小写归一后相等就算命中），返回清单里的原始写法；
// 命中不了就原样返回（调用方会把它补进选项）。
export function canonicalLoraPath(value, options = []) {
  const v = String(value == null ? "" : value);
  if (!v) return "";
  const key = _normLoraPath(v).toLowerCase();
  for (const o of Array.isArray(options) ? options : []) {
    if (typeof o === "string" && _normLoraPath(o).toLowerCase() === key) return o;
  }
  return v;
}

// lora_name 的选项：空占位 + 全量 LoRA 清单 + （若不在其中）当前值。
// 不再按 lora_dir 过滤——它是隐藏内部值，值域收窄只会让已选值被判「不可用」而拦住执行。
// 当前值放最后，保证「用户刚点的那个」不会被丢掉，也不会被挤到第一项/空值。
export function loraNameOptions({ names = [], current = "" } = {}) {
  const out = [""];
  for (const n of Array.isArray(names) ? names : []) {
    if (typeof n !== "string" || !n) continue;
    out.push(n);
  }
  if (current && !out.includes(current)) out.push(String(current));
  return out;
}

// lora_dir 的选项：全部 + 所有目录 + （若不在其中）当前值（目录被删/改名时不丢选择）。
export function loraDirOptions({ dirs = [], current = "", allDir = "（全部）" } = {}) {
  const out = [allDir];
  for (const d of Array.isArray(dirs) ? dirs : []) {
    if (typeof d === "string" && d && !out.includes(d)) out.push(d);
  }
  if (current && !out.includes(current)) out.push(String(current));
  return out;
}

// —— LoRA 页「当前」只读行（纯展示，不写任何控件值；只在 LoRA 页输出）——
// 固定：当前：<lora_name>；目录类：当前：<目录>（模式），（全部）→ 当前：（全部 LoRA）；
// 自定义列表：当前：已加入 <最近追加>（共 N 项） 或 当前：自定义列表 N 项；不使用：当前：不挂 LoRA。
export function loraStatusText({ loraMode, loraName, loraDir, loraCustom, lastAdded = "", allDir = "（全部）" } = {}) {
  const mode = normalizeComboValue(loraMode, LORA_MODES, "不使用");
  if (mode === "不使用") return "当前：不挂 LoRA";
  if (mode === "固定") {
    const n = String(loraName == null ? "" : loraName).trim();
    return n ? `当前：${n}` : "当前：（未选 LoRA 名称，用下拉点一个文件）";
  }
  if (mode === LORA_MODE_CUSTOM) {
    const count = parseCustomLoraList(loraCustom).length;
    const last = String(lastAdded == null ? "" : lastAdded).trim();
    return last ? `当前：已加入 ${last}（共 ${count} 项）` : `当前：自定义列表 ${count} 项`;
  }
  const d = String(loraDir == null ? "" : loraDir).replace(/\\/g, "/").replace(/^\/+|\/+$/g, "").trim();
  if (!d || d === allDir) return "当前：（全部 LoRA）";
  return `当前：${d}（${mode}）`;
}

// 该行只在 LoRA 页输出：返回 "" 表示「不输出、也不占位」（其它页不留空行）
export function loraCurrentLine({ page, ...rest } = {}) {
  if (page !== "lora") return "";
  return loraStatusText(rest);
}

// 第一页（词库与取值）状态面板里的一句提醒：LoRA 已启用 + 模式名，简短一行；不使用时不显示。
export function loraEnabledLine({ loraMode, loraCustom } = {}) {
  const mode = normalizeComboValue(loraMode, LORA_MODES, "不使用");
  if (mode === "不使用") return "";
  if (mode === LORA_MODE_CUSTOM) {
    const n = parseCustomLoraList(loraCustom).length;
    return `LoRA：已启用（${mode} ${n} 项）`;
  }
  return `LoRA：已启用（${mode}）`;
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
    title: "第三页：选择 LoRA（目录树，点目录/点文件按模式分别写入）、数量、权重模式与抖动、触发词拼接" },
];

// 页 → 控件名。必须覆盖 schema 的**全部**输入（漏掉的控件会一直显示、页与页之间就乱了）；
// control_after_generate 是前端为 seed 自动生成的「生成控制」组合框，也归第一页。
export const PAGE_WIDGETS = {
  main: ["template", "add_wildcard", "pick_mode", "seed",
         "control_after_generate", "max_tasks"],
  lora: ["lora_mode", "lora_count", "lora_count_mode", "lora_count_min", "lora_count_max",
         "lora_pick", "lora_custom",
         "lora_dir", "lora_name", "lora_weight_mode",
         "lora_weight", "lora_weight_min", "lora_weight_max", "lora_weights",
         "lora_weight_jitter", "lora_trigger_switch",
         "lora_trigger_layout", "lora_trigger_sep",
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
