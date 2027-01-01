# comfy_0DAYE

ComfyUI 自定义节点插件：提示词构建与图像工作流工具。分类：`0DAYE`。

[English](README.md) | **中文**

## 节点

| 节点 | 一句话说明 | 详细文档 |
|---|---|---|
| **蒙版分块重绘（Split Inpaint）** | 多区域切分重绘：蒙版自动分块、逐块重绘再贴回；支持编辑模式（Qwen Image 2.1 / Krea2）与图生图模式（SDXL 等）。 | [文档](docs/split_inpaint.zh-CN.md) |
| **文本缓存（Text Cache）** | 缓存上游 LLM 提示词：好结果冻结复用、手动覆盖、触发词前缀、每节点独立历史面板（加入 txt / 复制 / 回填）。 | [文档](docs/text_cache.zh-CN.md) |
| **多功能文本通配符（Text Wildcard Processor）** | 通配符提示词 + 批量派发 + LoRA 随机/轮转：Impact 同款语法、词库引用、四种取值方式、sidecar 触发词、一键批量排队。 | [文档](docs/text_wildcard.zh-CN.md) |
| **保存图像元数据（Save Image Metadata）** | 执行即存：主 PNG + 可选 JPEG/WEBP，写入 CivitAI 可识别的 A1111 元数据（提示词/参数/模型/LoRA 自动追溯）；文件名占位符与路径标签面板。 | [文档](docs/save_image_metadata.zh-CN.md) |
| **图像对比（Image Compare）** | 节点内 A/B 对比：划线 / 按住 / 透明度混合三模式；右键复制或保存原分辨率 PNG（含工作流元数据）。 | [文档](docs/image_compare.zh-CN.md) |
| **图像缩放（Image Scaling）** | 多功能缩放裁切：比例下拉 × 三种缩放模式，11 种裁剪 × 5 种算法；不接图可当分辨率选择器。 | [文档](docs/image_scaling.zh-CN.md) |
| **图像缓存预览（Image Cache Preview）** | 预览 + 历史回看：每张流经的图自动留档，缩略图条翻页回看；两级容量控制，磁盘占用有上限。 | [文档](docs/image_cache.zh-CN.md) |
| **图像缓存预览 + 保存（Image Cache Preview & Save）** | 预览 + 按需保存（**新建工作流推荐**）：默认只预览，「保存这张」或自动保存按格式判重落盘；附带缓存清理工具。 | [文档](docs/image_cache_save.zh-CN.md) |

两个基础节点（保存图像元数据 / 图像缓存预览）保留且继续可用，老工作流不受影响。

## 文档

全部节点详细说明：[docs/README.zh-CN.md](docs/README.zh-CN.md)

## 兼容性

- 基于官方 V3 节点 API 定义，旧版 **LiteGraph** 画布与新版 **Nodes 2.0（Vue）** 画布均可加载全部节点，工作流 JSON 双向互通。
- 最低已验证环境：**ComfyUI 0.41.0+（前端包 1.55+）**。无法识别 V3 节点的旧版本不受支持，请升级。

## 安装

- ComfyUI Manager：用 git 地址安装 `https://github.com/ooUwUoo/comfy-0DAYE.git`
- 手动：`cd ComfyUI/custom_nodes && git clone https://github.com/ooUwUoo/comfy-0DAYE.git`，然后重启 ComfyUI。

依赖：ComfyUI 0.41.0+（前端包 1.55+）、opencv-python、PyTorch。