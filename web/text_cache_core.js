// 文本缓存历史面板的纯逻辑（无 DOM / 无 app.js 依赖，可离线单测）—— comfy_0DAYE
// 与后端 text_cache.py 的约定单一来源：
//   - 历史上限 history_max：默认 100、下限 1、上限 1000、步长 1（超出按先进先出丢最旧的）；
//   - history_index 的可选上限恒为 history_max - 1；
//   - 面板每屏 ROWS_PER_PAGE 条分页（纯展示，不改变条目本身的编号与操作）；
//   - 「加入」后端返回三种状态：appended / exists / error。

export const DEFAULT_HISTORY_MAX = 100;
export const MAX_HISTORY_MAX = 1000;
export const ROWS_PER_PAGE = 100;

// 面板按钮文案（唯一来源，history_panel.js 直接引用，避免两处漂移）
export const BTN_LABELS = {
  append: "加入",
  copy: "复制",
  fill: "回填",
};
export const BTN_TIPS = {
  append: "把这条文本追加到节点参数「加入文件路径」指定的 txt 文件（追加不覆盖；已存在则跳过）",
  copy: "复制这条文本到剪贴板",
  fill: "把这条文本填回 override_text 并切到自动模式",
};
export const PAGE_LABELS = {
  prev: "上一页",
  next: "下一页",
};

// history_max 兜底：非法值回落默认，再钳到 [1, MAX_HISTORY_MAX]（与后端 _norm_history_max 同规则）
export function normHistoryMax(value) {
  const n = Math.floor(Number(value));
  if (!Number.isFinite(n)) return DEFAULT_HISTORY_MAX;
  return Math.max(1, Math.min(MAX_HISTORY_MAX, n));
}

// history_index 控件的动态上限（0 = 最近一条，所以上限是 history_max - 1）
export function historyIndexMax(historyMax) {
  return normHistoryMax(historyMax) - 1;
}

// 空面板文案：上限数字跟着 history_max 走（旧版这里硬编码「最多 50 条」）
export function emptyHistoryText(historyMax) {
  return `（暂无历史：运行一次后自动显示；最多 ${normHistoryMax(historyMax)} 条，`
    + `每屏 ${ROWS_PER_PAGE} 条，悬停看全文）`;
}

export function pageCount(total, pageSize = ROWS_PER_PAGE) {
  const n = Math.max(0, Math.floor(Number(total) || 0));
  const size = Math.max(1, Math.floor(Number(pageSize) || ROWS_PER_PAGE));
  return Math.max(1, Math.ceil(n / size));
}

// 取某页的条目：返回当前页（越界自动钳制）与分页信息；条目本身原样返回（含后端编号）
export function pageSlice(entries, page, pageSize = ROWS_PER_PAGE) {
  const list = Array.isArray(entries) ? entries : [];
  const size = Math.max(1, Math.floor(Number(pageSize) || ROWS_PER_PAGE));
  const pages = pageCount(list.length, size);
  const wanted = Math.floor(Number(page) || 0);
  const current = Math.min(Math.max(0, Number.isFinite(wanted) ? wanted : 0), pages - 1);
  const start = current * size;
  return {
    items: list.slice(start, start + size),
    page: current,
    pages,
    total: list.length,
    start,
  };
}

// 分页信息文案：页码 + 总页数 + 总条数
export function pageLabel(page, pages, total) {
  return `第 ${page + 1}/${pages} 页 · 共 ${total} 条`;
}

// 「加入」写入的是一行：换行压成空格、去首尾空白（与后端 _one_line 同规则，供离线测试对照）
export function normalizeAppendLine(text) {
  return String(text ?? "").replace(/\s*[\r\n]+\s*/g, " ").trim();
}

// 「加入」结果 → 面板提示形态：
//   appended / exists → 快捷闪烁（不打断操作）；其余一律 alert 弹明确错误，绝不静默失败
export function appendResultText(status, message) {
  const msg = String(message ?? "").trim();
  if (status === "appended") {
    return { mode: "flash", text: "已加入", detail: msg || "已追加到文件" };
  }
  if (status === "exists") {
    return { mode: "flash", text: "已存在", detail: msg || "已存在，跳过" };
  }
  return { mode: "alert", text: msg || "加入失败（未知错误）", detail: msg || "加入失败" };
}
