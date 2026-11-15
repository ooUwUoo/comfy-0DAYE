# Text Cache

[中文](text_cache.zh-CN.md) | [Back to README](../README.md)

Node that buffers the text output of upstream LLM nodes (prompt expansion / translation, etc.), so you don't have to re-run the LLM every time you want to reuse a good result.

**Category:** `0DAYE`

> UI option values are shown in Chinese in the node; the English gloss in parentheses is for reference.

## Modes (`mode`)

| Mode | Behavior |
|---|---|
| `自动` (auto, default) | Priority: ① `override_text` non-empty → output & record it; ② upstream `text` non-empty → pass through & record; ③ otherwise (upstream muted / unconnected) → output `history[history_index]` |
| `上游` (upstream) | Always output upstream `text` (recorded when non-empty) |
| `历史` (history) | Always output `history[history_index]` — reuse the last result |

## Inputs / Outputs

| Input | Description |
|---|---|
| `text` | Connect the upstream LLM output — a socket-only input port (green dot, no textbox; sits below the widgets as it is optional). When the upstream group is **muted (Ctrl+M)**, this receives empty → `自动` falls back to history automatically |
| `trigger_text` | Dynamic trigger words — a socket-only port; connect a loader's `trigger_words` output (e.g. LoraManager). Only active LoRAs contribute words. Ignored when unconnected/muted |
| `prefix_switch` | Manual-prefix switch (default off). When off, the words in `prefix` are not prepended, but the widget **stays visible and keeps its content** (re-enabling applies it immediately); the dynamic `trigger_text` port is unaffected |
| `prefix` | Manual trigger-word prefix (multiline widget; separate multiple words with commas/Chinese commas/newlines; the small dot in front of the widget can also be dragged to convert it into an input port — the widget then collapses and a visible, disconnectable port remains). Always prepended to the **start** of the final output regardless of mode; edit freely at any time; only applied when `prefix_switch` is on |
| `override_text` | Manual override text (multiline widget; the small dot in front of the widget can also be dragged to convert it into an input port). Highest priority in `自动` mode; output & recorded. Clear it to return to live passthrough (the `清空下框` button in the panel header clears it in one click) |
| `history_key` | `-1` = auto (each node instance gets its own isolated history via its instance id). Set the same number on multiple nodes to share one history |
| `history_index` | Which history entry to output: `0` = latest, up to `49`. Because used entries are auto-promoted to the top, this widget is reset to `0` after such a run (pointing at the entry just used), so the next run won't pick a different text after indices shift |

Outputs: `text` (result), `history_list` (numbered history with full text, `⏎` = newline placeholder).

## Trigger-word prefix (LoRA keywords)

The final output is always:

```
words from the prefix widget + words from the trigger_text port (order preserved, de-duplicated) + ", " + body text chosen by the mode
```

- Trigger words are fixed at the **start** (CLIP positional attention gives more weight to early tokens); manual-widget words come before dynamic-port words.
- The widget and the port **stack**: for LoRAs without bundled trigger words (self-trained / no CivitAI metadata), just type the words into `prefix`.
- History always stores the fully composed text; when a history entry is filled back (`回填`) and already starts with the current prefix, the prefix is not duplicated.
- **Edit words while the body is frozen**: `override_text` freezes only the body while `prefix` stays independent — adding/removing trigger words after freezing takes effect on the next run without breaking the freeze.
- Typical wiring: `Lora Loader (LoraManager).trigger_words` → `trigger_text`; LLM output → `text`; node output → CLIPTextEncode. With the Save Image Metadata node, the full text including trigger words reaches image metadata in the same run via the history fallback — no second run needed.

## History

- Keeps the latest **50** entries per key; **used entries are promoted to the top**: replaying an older entry (auto history fallback, explicit "历史" mode, or after filling it into the override box) moves it to index 0 — de-duplicated across the whole list, so the count never grows and no duplicate entries appear; only brand-new text adds an entry
- When a new prefix is applied to an older entry, the bare body is remembered so switching prefixes restores it first instead of stacking ("new prefix, old prefix, body")
- **Persisted** to `ComfyUI/user/0DAYE/text_cache_history.json` (user data folder — survives plugin updates/reinstalls) and automatically restored after a ComfyUI restart, so history in your workflows survives restarts
- The node's built-in panel lists the entries with hover-to-read-full-text, plus `复制` (copy to clipboard) and `回填` (fill back into `override_text`) per row; the panel header has three clear buttons — `清空上框` (clear `prefix`), `清空下框` (clear `override_text`), `清空历史` (clear this node's history, including the on-disk file; irreversible); refreshes automatically after each run, and the panel restores its content directly after a restart

## Tips

- To freeze the last good result: **mute (Ctrl+M) the upstream LLM group** — `自动` mode will keep outputting the previous text. **Bypass (Ctrl+B) does NOT trigger this**: bypass passes data through unprocessed, which is indistinguishable from live output, so use the explicit `历史` mode or fill `override_text` instead.
- `回填` writes the selected entry into `override_text` and switches `mode` back to `自动`, so the filled text takes effect immediately.
- UI: `text` is a socket-only port (no textbox); the history panel has its own drag handle at the bottom edge that **adjusts only the panel height (80–1000px)** without affecting the prompt box or other controls above; dragging the node's bottom-right corner only stretches the `override_text` area (native front-end behavior). Panel height persists with the workflow.
