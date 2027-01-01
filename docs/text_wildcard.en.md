# Text Wildcard Processor

A prompt wildcard node: template + word lists + LoRA + batch dispatch in one node.
Category: `0DAYE`; node id: `TextWildcardProcessor`.

Word lists come **only from this plugin's own roots** (the default word-list dir, the plugin's shipped `wildcards/`, and every path you register in `wildcard_roots.txt`).
**No third-party plugin directories are read any more** (impact pack's `wildcards/` and `impact-pack.ini` were removed entirely).

## UI: three tabs

A tab bar inside the node; each tab remembers its own height (saved with the workflow) so switching never jumps:

| Tab | Contents |
|---|---|
| 词库与取值 (default) | template, add-wildcard tree, pick mode, seed (with generate control), max tasks; below it the status panel and 11 buttons (8 in the main row + a pause/resume/abandon row) |
| 高级与派发 | max depth, sequence scope, batch source, fixed line index, state key, CLIP weight, dispatch index, dispatch cursor, dispatch mode, clean-on-stop, clean-on-error |
| LoRA | LoRA mode, count and count mode, min/max count, pick LoRA (tree), custom LoRA list, weight mode, weight, weight bounds, weight jitter, trigger switch, trigger layout/separator, dynamic trigger port, LoRA seed offset |

Widgets converted into input sockets stay visible on every tab (otherwise the link endpoint would vanish); hidden widgets keep their values and serialize normally.
Hover a tab to see what it holds.

## Syntax

| Form | Meaning |
|---|---|
| `{a|b|c}` | Random branch (one per expansion) |
| `{2::a|1::b}` | Weighted branch (weights affect random probability only, not counting) |
| `{2$$a|b|c}` | Multi-select: draw 2 distinct items, joined with `, ` |
| `{2$$ and $$a|b|c}` | Multi-select with a custom separator |
| `{1-3$$a|b|c}` | Multi-select: draw a random 1–3 items |
| `{1-100}` | Numeric range (inclusive, step 1, integer output) |
| `{1.0-2.0:0.1}` | Numeric range (step 0.1, printed with the step's decimals) |
| `__key__` | Reference a wildcard file, pick one line |
| `__dir__` | Reference a directory, pick one file from it (recursively) |
| `3#__key__` | Draw 3 distinct lines (`P(n,3)` permutations) |
| `__*/name__` | The wildcard named `name` under any subdirectory |
| `__*pat*__` | fnmatch-style match against file names / relative paths |

Wildcard file rules:

- One entry per line; blank lines skipped; lines starting with `#` are comments.
- Per-line weight: `2.0::text` (higher = picked more often).
- Lines may reference other wildcards / branches / ranges; expansion is recursive.
- Encodings are tried in order `utf-8-sig → utf-8 → GBK → latin-1` (BOM detected; Chinese ANSI lists no longer turn into mojibake). If a list is not UTF-8 the status line and the run report both warn "N 个词库按 GBK/latin-1 解码" — re-save the file as UTF-8 if the text looks garbled.
- A file that exists but only holds blank/comment lines reports "词库无有效行", while a genuinely missing file reports "缺词库". Line/combination counts never double when the same directory is picked up by several roots (duplicate roots are skipped by real path).
- Escape with `\{ \} \| \: \$ \# \_ \\` (e.g. `\{a\|b\}` yields the literal `{a|b}`).
- Nested braces (`{a|{b|c}}`) are not supported and are kept as plain text.

## Word list roots

Scanned automatically (the 添加通配符 tree dropdown lists every directory and file as a root-relative path, directories as `…/（整个目录）` leaves):

1. `ComfyUI/user/0DAYE/wildcards` (created on demand) — put your own lists here; survives plugin updates.
2. `wildcards/` inside the plugin folder (shipped with the plugin and created on demand; `example/示例词库.txt` shows the syntax).
3. `ComfyUI/user/0DAYE/wildcard_roots.txt` — the **recommended** way to add roots: one path per line, `#` starts a comment, blank lines ignored, optional `label | path` (spaces around the pipe are fine). Absolute paths, UNC paths, `%ENV%` and paths relative to the ComfyUI root are supported. A commented `wildcard_roots.example.txt` template is generated on first run — copy it and drop the `#`.
4. `ComfyUI/user/0DAYE/wildcard_roots.json` — **legacy compatibility only** (JSON array or `{"roots": [...]}`, items `"path"` or `{"label","path"}`); when both exist they are merged with **txt first**.
**Third-party plugins are no longer scanned**: impact pack's `wildcards/` folder and the `custom_wildcards` entry in `impact-pack.ini` are ignored. To keep using those lists, register their paths in `wildcard_roots.txt` (e.g. `通配符 | E:\通配符`).
### Which directories show up

- **Group name = real folder name**: `E:\通配符` shows as `通配符`; both `user/0DAYE/wildcards` and the plugin's own folder show as `wildcards`. A label is used only when you write `label | path` in `wildcard_roots.txt`. No extra `个人词库/…` wrapper is ever inserted.
- **A root needs at least one real list file** (`.txt` / `.wildcard`). These do **not** count: an empty folder, folders that merely contain other empty folders, explanatory files such as `README.txt`, and the plugin's shipped `example/示例词库.txt`. So by default the plugin's `wildcards/` (README + example only) is hidden; drop your own `.txt` there — or add a list inside `example/` — and it appears immediately.
- The default word-list dir follows the same rule, so empty placeholders never push your own paths down.
- Duplicate labels get a suffix (`Impact2`); the same physical directory keeps only its first label.
- Roots that are configured but **currently missing** (typo, deleted folder, unplugged drive) show up in the `missing` field of `/wildcard/dirs` and the panel status line warns "词库根不存在：…" — nothing crashes and execution is unaffected; each `missing` item carries `source` (`txt` / `json`).

The index has a 2-second TTL; press **刷新词库** on the panel to rescan immediately. Key matching order: full relative path → file stem → path suffix, compared ASCII-lowercased with spaces turned into hyphens (`Char Roles/My File.txt` → `char-roles/my-file`).

A root that has subdirectories is listed as **`root/（整个目录）`** plus its subdirectories: the tree dropdown groups values by `/`, so also listing the bare root would show a group header and a same-named leaf (looks duplicated).

### Legacy keys from older workflows

- `用户/…`, `插件/…`, `个人词库/…`, `内置词库/…` are mapped onto the current root names (the real folder names) and keep resolving.
- `Impact/…` (including `Impact/（整个目录）`): impact directories are no longer read, but the node strips `Impact/` and looks for a directory with the **same relative path** inside the remaining roots (`Impact/samples` → `samples` under one of your roots); if that fails it retries by list file name. On a hit it resolves normally and the status line / report states "原 Impact 词库已不再读取；已按相对路径（或文件名）在现有词库根里找到：…". With no hit you get an explicit "register it in wildcard_roots.txt" hint instead of a silent empty string.
- If you named one of your own roots `Impact`, it resolves as a normal root and no hint is emitted.

**There is now a single place to pick a library: the 「添加通配符」 directory tree** (see "Add-wildcard and output preview" below). The old 「词库目录」 and 「词库文件」 dropdowns have been merged into that tree and removed from the schema entirely (early development, no legacy-workflow compatibility kept).

## Pick modes

| Mode | Behaviour |
|---|---|
| 随机 (random) | Seeded random; the seed has `control_after_generate` so it changes per run |
| 顺序 (sequential) | One item per run (takes the next line); the cursor is persisted in `user/0DAYE/wildcard_state.json`, wraps at the end and resumes after a restart |
| 固定 (fixed) | Always line `line_index` (1-based, wraps when out of range) |
| 全部(批量) (batch, default) | Emits a whole batch: `按行` = one per reference line, `按组合` = one per structural combination; capped by `max_tasks` |

- The old 「逐行推进」 (line advance) mode was identical to 「顺序」 and has been folded into it: workflows saved with the old value are rewritten to 「顺序」 on load (no node re-creation needed, behaviour unchanged).

- The panel shows a permanent one-line **pick-mode explanation** right below 「输出预览」 (e.g. 「取值方式：固定 —— 永远取第 2 行」) and updates as soon as the mode changes, so there is nothing to guess.

With an **empty template** the node outputs nothing (both the preview and the status line tell you to pick a library with 「添加通配符」). The **template input box** is about 6 lines tall by default (`computeLayoutSize` minHeight=150px) and grows up to 420px when you drag the node taller. A template with text but no reference yields 1 item and the panel warns about it.

`sequence_scope` narrows what "sequential" means:

- `仅词库行` (default): only word-list lines advance; `{a|b}` branches stay seeded-random.
- `整句模板`: branches and numeric ranges in the template advance too.

Cursors are keyed by node (`state_key`) plus wildcard, so multiple wildcards advance independently.

## Batches and dispatch

- Batch results are exposed through `text_list` (list output) so downstream nodes run once per item; `text` is the first item.
- `max_tasks` caps a single run (1–1000, default 20; the batch size is min(lines of that reference, this value)); the overflow is dropped and reported in the status line.
- Panel **批量排队** = dispatch mode: the frontend POSTs `/prompt` once per item with its own `prompt_id`, `extra_data.0daye_batch`, and a rewritten `dispatch_index` / `dispatch_cursor`. Queueing pins the **current cursor into `dispatch_cursor`** (0 is a valid pinned value), so the batch no longer shifts even if another run advances the cursor meanwhile (the "起 N" in the report is that pinned value).
- **Dispatched batches advance the cursor**: after each dispatched item completes, the main wildcard cursor moves to `pinned start + dispatch_index + 1` (forward only, never backwards). Queueing another batch after a full run **continues from the next line** instead of repeating the same rows; stopping / pausing / abandoning leaves the cursor at the last completed item, so the next batch resumes from the breakpoint. 「按组合」 enumeration does not use the cursor and never advances it.
- While queueing, 批量排队 / 停止本批 / 仅停当前 / 清理上批 are disabled to prevent double queueing or accidental clearing, and queueing forces a fresh count first — if the batch size cannot be obtained it aborts instead of silently queueing a single item.
- Each queued prompt gets its own seed following the `生成控制` widget: `randomize` uses one random base per batch and increments per item (60 distinct seeds), writing the base back to the seed widget; `increment/decrement` shift along; `fixed` keeps a single seed for the whole batch. ComfyUI's native Queue button keeps using the frontend's own randomization.
- **停止本批** clears the remaining items of this batch; **仅停当前** interrupts only the running one; **清理上批** only touches an *older* batch and tells you to use 停止本批 when it points at the current one. All three delete strictly by batch id and never call `wipe_queue`.
- On interrupt / error the remaining items are cleaned automatically (advanced toggles `auto_clean_stop` / `auto_clean_error`).
- **删同节点项** lists and deletes same-node legacy queue items that carry no batch tag (read-only list + confirmation + server-side whitelist; ids outside it are ignored and reported).
- **重置轮转** clears only this node (`state_key`); with `state_key=-1` you get an extra confirmation and the backend additionally requires an explicit `all=true` before wiping every node's cursors.
- ⚠ **全部(批量) without dispatch** produces all N items inside **one execution**: you get N images, but 保存图像元数据 can only resolve the **first** prompt (the backend records just the first result of the run). Use **批量排队** when you need per-image metadata — every item runs separately and records its own. The panel status line warns about this too.
- Duplicate state keys are reported **read-only**: if another wildcard node in the same graph uses the same `state_key`, the status line shows "状态键 N 与节点 #M 重复" because both nodes share one cursor (intentional sharing is still allowed and never blocked).

## LoRA

| Widget | Meaning |
|---|---|
| `lora_mode` | off / fixed (`lora_name`) / random from folder (`lora_count` per item) / batched from folder (same set for the whole batch) / rotating cursor (persisted) / custom list (picks from `lora_custom`: fixed count = first N in list order, random range = N random picks from the list; N comes from the count settings) |
| `lora_count` | Items per task (1–10, without replacement); `lora_count_mode=范围随机` picks between min and max |
| `lora_dir` | Subdirectory under `models/loras` (includes its subdirectories); unused by fixed and custom-list modes |
| `lora_pick` | One shared tree dropdown (directories fold on `/`, `dir/（整个目录）` are directory leaves, everything else is a file). Behaviour follows `lora_mode`: **自定义列表** file → appended to `lora_custom` (repeatable, resets to empty, duplicates skipped with a notice), directory → notice only; **固定** file → written to `lora_name`, directory → notice only; **目录随机 / 目录批量 / 目录轮转** directory → written to `lora_dir` and options refreshed, file → its parent directory is written instead (files at the root =（全部）) with a notice; **不使用** notice only. It is only an editor: values go back to `lora_dir` / `lora_name` / `lora_custom` (the first two are hidden on the LoRA page but still submitted) |
| `lora_custom` | One entry per line (or comma separated): `name` or `name:weight`. Names are paths relative to `models/loras`, extension kept (`anime/a.safetensors`) — exactly the form `lora_pick` appends. Fixed count = first N in list order, random range = N distinct random picks from the list (N = `lora_count` or a min–max random, **default 1** — set the count to the list length to attach them all); an explicit `:weight` overrides the weight mode; an empty list attaches nothing, and names missing from the LoRA index are reported instead of silently attached |
| `lora_weight_mode` | fixed / random range / weight list (cycled) |
| `lora_weight` | Default 1.0, range 0–2, step 0.05 |
| `lora_weight_jitter` | Adds ±value to the final weight (0 = off) |
| `lora_clip_weight` | `<0` writes one weight; `≥0` writes `<lora:filename:w:clip>` |
| Trigger words | Resolved by priority: `<name>.trigger.txt` > training words in `<name>.metadata.json` / `.civitai.info` / `.json` > `<name>.txt` > the `trigger_text` port. One LoRA takes the first source that hits; words from every source are merged, deduplicated, and **always prepended** (sidecar words first, port words after). Two layouts: **整段一行** joins all words with the separator into one block; **每 LoRA 一行** gives each LoRA its own line (words of one LoRA still joined by the separator, newlines between LoRAs and between the trigger block and the body; port words get their own line). To add words by hand, just type them in the template. Metadata fields understood: `civitai.trainedWords`, top-level `trainedWords`, `activation text` (plus `activationText`/`activation_text`), and an explicitly marked "Trigger words:" section inside `description`; nested structures are searched too (dicts and lists, depth ≤ 3 — e.g. the Civitai API's `modelVersions[].trainedWords`). **`tags` are never used** (Civitai tags are model attributes, not trigger words). Broken files / missing fields are skipped and reported. Names may omit the extension or the subdirectory. If the metadata lives outside the LoRA folders, list one mirror root per line in `user/0DAYE/lora_meta_roots.txt` (not needed when sidecars sit next to the model) |

Tags look like `<lora:a:1.0>` (**filename only, one decimal weight**) and are **always collected at the end of the prompt**, separated by a single space — including any `<lora:…>` you hand-wrote in the template (deduplicated by name; the node's own weight wins). `lora_list` holds one tag string per task, `lora_syntax` the first one.

**No local paths in tags**: whether a LoRA comes from the dropdown (`anime/a.safetensors`), the custom list or a subdirectory rotation, the tag keeps only the filename and drops `.safetensors`-style extensions. That is the common Civitai / A1111 form (same as LoraManager's legacy default), and name-based resolvers (LoraManager text loader, LoRA Syntax → Path, …) resolve filenames fine. A subdirectory in the tag travels with the prompt into image metadata, which both leaks your local folder layout and stops Civitai from matching the resource. When you need an exact path, wire a LoRA loader node — this node only produces text tags.
**The trade-off is name ambiguity**: same-named LoRAs in different subdirectories collapse into one tag (`anime/a.safetensors` and `style/a.safetensors` both become `<lora:a:1.0>`), and a name-based resolver can only hit one of them; rename the files (e.g. `a_anime` / `a_style`) if you need to tell them apart.

## Outputs

| Output | Meaning |
|---|---|
| `text` | First final prompt (with LoRA tag and trigger words) |
| `text_list` | Every prompt in the batch (list output) |
| `lora_list` | LoRA tag string per task (list output) |
| `lora_syntax` | LoRA tag string of the first task |
| `picked` | Summary of the word-list lines actually picked |

## Panel

The in-node panel shows: the template's first reference (引用：__x__; "模板里没有 __词库名__ 引用" when the template has no reference, and a 添加通配符 hint when the template is empty), its line count, file count, structural combination count (not deduplicated), batch size, cursor, LoRA mode and the last picked line.
Buttons: 刷新词库 / 重新统计 / 重置轮转 / 批量排队 / 停止本批 / 仅停当前 / 清理上批 / 删同节点项, plus a second row 暂停本批 / 继续本批 / 放弃本批.

## Add-wildcard and output preview

- **添加通配符 (add wildcard)** — the combo right below the template is a directory tree (directories and files mixed in one tree, grouped by `/`; directories show up as leaves suffixed with `/（整个目录）`). Picking a **file** appends `__file_path__, ` to the template; picking a **directory** appends `__dir_path__, ` (the whole directory acts as one wildcard pool: one random line, or line-by-line in batch mode). Each pick **accumulates** without overwriting and auto-appends `, ` — the Impact-style "click to add" flow, with directories addable and addable multiple times.
- **Directories and files live in one tree**: a directory leaf (`…/（整个目录）`) appends `__dir__` (whole directory as the library: one random line, or every line in batch mode); a file appends `__file__`.
- **「选择 LoRA」 (pick LoRA, LoRA tab) follows the same rules**: click the `（整个目录）` leaf or a file and the current LoRA mode decides what gets written (fixed = write the name, custom list = append, directory modes = use that file's directory or the whole directory); clicking a directory in fixed/custom-list mode only shows a hint.
- **输出预览 (output preview)** — shows the resolved result for the current settings (first item, plus "本批共 N 条" when batching). It is a **strictly read-only** dry-run: no cursor advance, no "last result" record, no disk writes — so it can never pollute the prompt fallback used by 保存图像元数据. Refreshes when you hit 重新统计 or 刷新词库.
- The node is a **pure text node**: every input has a default, so it produces output **without any upstream connection** (just pick a library with 「添加通配符」 to write it into the template).
- **List cache**: the full wildcard / LoRA lists are shared page-wide (30 s TTL, one request for all nodes; unchanged lists do not rebuild the dropdowns). Use 刷新词库 right after adding libraries or LoRAs.

## Pause and resume (finished items are never re-run)

ComfyUI has **no queue pause**: after an interrupt the next pending item starts immediately. This node therefore pauses by "withdraw + snapshot":

- **暂停本批 (pause)**: by default it **waits for the current item to finish** (polls every 1.5 s), then removes the remaining items of this batch from the queue and writes a snapshot to `user/0DAYE/wildcard_batches.json` (atomic write, at most 2 paused batches, 7-day TTL, corrupt file backed up as `.corrupt-<ts>` and rebuilt). While waiting the button becomes "等待当前完成…（点此立即中断）"; clicking again interrupts the running item and counts it as pending.
- **继续本批 (resume)**: puts the snapshot's original queue entries back **verbatim** (prompt_id, `dispatch_index`, `dispatch_cursor`, per-item seed and sensitive fields), so content matches what you saw when pausing, intra-batch order is kept and finished items are not re-run. Repeat clicks are idempotent (ids already queued are skipped). Resumed items are appended to the end of the queue, never jumping ahead.
- **放弃本批 (abandon)**: deletes the snapshot; remaining items are not executed (finished ones are unaffected).
- Matching is strictly by `extra_data.0daye_batch.id`; it **never calls `wipe_queue`** and never touches other workflows or other plugins' jobs.
- While paused, 批量排队 / 停止本批 / 仅停当前 / 清理上批 are greyed out; clicking 批量排队 then tells you to resume or abandon first.
- The status line shows `本批 N：完成 X / 待跑 Y / 暂停中（time）`.
- If you changed template/word list/seed after pausing (fingerprint check), resume still replays the **old** content and tells you to abandon first if you want the new settings.
- Survives a ComfyUI restart: the queue and history live in memory and are lost, but the snapshot is on disk, so resume continues from the recorded `done` set.

Counting is debounced (500 ms) with a 600 ms timeout: timeouts fall back to `>1e6` with a retry hint. Counts are exact up to 1,000,000, show `>1e6` above that, and report "无法精确统计" when the lists contain reference cycles.

## State and files

- `ComfyUI/user/0DAYE/wildcard_state.json`, shaped `{"seq":{},"lora_seq":{},"last":{},"batch":{}}`, written atomically (tmp + `os.replace`).
- Cursor maps are LRU-capped (512 cursors, 64 `last` entries) so the file cannot grow forever.
- With `state_key=-1` (default) the frontend writes the node id into the widget, isolating each node's cursor; copy-pasted nodes inherit the original number (shared cursor) — change the number to separate them.

## FAQ

- **Combination count shows `>1e6`**: the template is simply huge; counting is display-only and does not affect execution.
- **List edits are not picked up**: press **刷新词库**; the index TTL is 2 s and file contents invalidate on `mtime+size`.
- **Sequential mode seems stuck**: check whether several nodes share the same `state_key`, or press **重置轮转**.
- **Want to change the template after queueing a batch**: press **停止本批** to clear the remaining items, then queue again.
- **Chinese list shows mojibake**: the panel warns "N 个词库按 GBK/latin-1 解码"; re-save the file as UTF-8 and press **刷新词库**.
- **Report says "词库无有效行"**: the file was found but only contains blank / `#` comment lines.
- **Sequential order jumps after copy/paste**: a duplicated node automatically rewrites `state_key` to its own new node id (recorded in `properties.odWcStateKey`), so two nodes never share one cursor. If you *manually* set both nodes to the same `state_key`, they do share it — that is intentional and not blocked.
- **Cursor suddenly reset**: a corrupt `wildcard_state.json` is backed up to `wildcard_state.json.corrupt-<timestamp>` at startup, recreated empty, and a warning is printed in the backend log — the backup still holds the old cursors.
- **Report shows "派发序号 N 越界"**: the batch size shrank after queueing (e.g. `max_tasks` changed); that item falls back to the last entry and says so instead of silently emitting the first one.
