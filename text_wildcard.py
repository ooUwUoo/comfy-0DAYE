# -*- coding: utf-8 -*-
"""多功能文本通配符：模板 + 词库 + LoRA + 批量派发。

节点层只做三件事：声明 schema、把参数交给引擎、组装输出。
全部语法/计数/轮转/LoRA 逻辑在 wildcard_engine.py（纯逻辑，可离线测试）。
"""

from comfy_api.latest import io

from . import wildcard_engine as engine

LORA_ALL = "（全部）"


def _lora_dir_options():
    try:
        opts = engine.lora_dirs()
    except Exception:
        opts = []
    return [LORA_ALL] + opts


class TextWildcardProcessor(io.ComfyNode):
    """多功能文本通配符：通配词语法 + 批量派发 + LoRA 随机/轮转 + 触发词拼接。"""

    @classmethod
    def define_schema(cls):
        lora_dirs = _lora_dir_options()
        lora_list = [""] + engine.lora_names_in("")
        return io.Schema(
            node_id="TextWildcardProcessor",
            display_name="Text Wildcard Processor",
            category="0DAYE",
            inputs=[
                io.String.Input(
                    "template",
                    multiline=True,
                    default="",
                    tooltip=(
                        "写提示词模板。可用写法：{a|b} 随机分支、{2::a|1::b} 带权重分支、"
                        "{2$$a|b|c} 抽 2 个、{1-100} 与 {1.0-2.0:0.1} 数值范围、__词库名__ 引用词库、"
                        "3#__词库名__ 一次抽 3 行、__*/名字__ 与 __*关键*__ 按通配符找词库；"
                        "转义用 \\{ \\} \\| \\: \\$ \\# \\_ \\\\。\n"
                        "注意：不支持嵌套花括号（{a|{b|c}} 按纯文本保留）；"
                        "选词库请用上面的「添加通配符」目录树（会往这里追加 __路径__, ）。"
                        "模板完全留空时不输出（先在上面选一个词库）。"
                    ),
                ),
                io.Combo.Input(
                    "add_wildcard",
                    options=[""],
                    default="",
                    tooltip=(
                        "添加通配符：点开是一个「目录树」下拉，目录和文件混在同一棵树上。"
                        "选一个文件 → 往「提示词模板」末尾追加 __文件路径__；"
                        "选一个目录（树里带「/（整个目录）」后缀的叶子）→ 追加 __目录路径__"
                        "（等于从该目录递归随机取一个文件），都会自动加一个逗号，可连续添加多个。\n"
                        "注意：它只是往模板里写引用的快捷方式，本身不参与执行，选完自动跳回空；"
                        "真正生效的仍是模板里写下的 __路径__ 写法。"
                    ),
                ),
                io.Combo.Input(
                    "pick_mode",
                    options=["随机", "顺序", "固定", "全部(批量)", "逐行推进"],
                    default="全部(批量)",
                    tooltip=(
                        "取值方式（默认「全部(批量)」；面板「输出预览」下方会常驻一行当前说明）：\n"
                        "随机=每次按种子从词库随机抽 1 行（同种子同结果）；"
                        "顺序=每次取下一行并记住进度（重启接着来）；"
                        "固定=永远取「固定序号」那一行；"
                        "全部(批量)=一次输出多条（按行/按组合，见「批量来源」，条数 = min(引用行数, 最大任务数)）；"
                        "逐行推进=与「顺序」等价，每次只输出 1 条并推进 1 行。\n"
                        "注意：顺序/逐行推进的进度记在「状态键」上（复制节点会换新键）；"
                        "固定模式不看种子；全部(批量) 会被「最大任务数」截断。"
                    ),
                ),
                io.Int.Input(
                    "seed",
                    default=0,
                    min=0,
                    max=0xFFFFFFFFFFFFFFFF,
                    control_after_generate=True,
                    tooltip=(
                        "种子：随机取值、多选、LoRA 抽取都用它。后面跟着的「生成控制」决定每次执行怎么变："
                        "randomize 自动换、fixed 固定、increment/decrement 递增递减。\n"
                        "注意：固定/顺序模式不吃种子；点面板「批量排队」时前端会给每条任务分一个种子"
                        "（随机基准逐条 +1），所以整批不会重复。"
                    ),
                ),
                io.Int.Input(
                    "max_tasks",
                    default=20,
                    min=1,
                    max=1000,
                    tooltip=(
                        "单次执行最多产出多少条（1~1000，默认 20）。对「全部(批量)」与面板「批量排队」的条数生效："
                        "条数 = min(该引用行数, 这个值)。\n"
                        "注意：随机 / 顺序 / 固定 / 逐行推进本来就只出 1 条，这个值对它们无效；"
                        "超出上限的部分会被丢弃并在报告里说明。"
                    ),
                ),
                io.Combo.Input(
                    "batch_source",
                    options=["按行", "按组合"],
                    default="按行",
                    advanced=True,
                    tooltip=(
                        "只有取值方式=全部(批量) 时才生效。按行=主词库每一行出一条；"
                        "按组合=把模板里的 {a|b}、数值范围、词库行数组合起来逐项枚举。\n"
                        "注意：按组合的组合数可能极大（仍受「最大任务数」截断）；"
                        "模板里没有词库引用时，「按行」只会出 1 条。"
                    ),
                ),
                io.Int.Input(
                    "line_index",
                    default=1,
                    min=1,
                    max=999999,
                    advanced=True,
                    tooltip=(
                        "取值方式=固定 时用：取词库第几行（1 起）。\n"
                        "注意：超过总行数会按行数循环；其它取值方式下这个值无效。"
                    ),
                ),
                io.Int.Input(
                    "state_key",
                    default=-1,
                    min=-1,
                    max=999999,
                    advanced=True,
                    tooltip=(
                        "进度（游标）存在哪个键上。-1=自动：节点创建时写入自己的编号，各节点互不干扰；"
                        "填同一个数字可以让多个节点共享同一份进度。\n"
                        "注意：复制粘贴节点会自动换新键（否则两个节点抢同一份进度）；"
                        "改这个值等于把「顺序 / 逐行推进」的进度重置。"
                    ),
                ),
                io.Int.Input(
                    "max_depth",
                    default=64,
                    min=1,
                    max=256,
                    advanced=True,
                    tooltip=(
                        "词库递归展开的最大层数（1~256），用来防止 A 引用 B、B 又引用 A 的死循环。\n"
                        "注意：超过层数的地方会保留 __原文__ 并在报告里提示；调太小会让深层嵌套展开不全。"
                    ),
                ),
                io.Combo.Input(
                    "sequence_scope",
                    options=["仅词库行", "整句模板"],
                    default="仅词库行",
                    advanced=True,
                    tooltip=(
                        "「顺序 / 逐行推进」管到哪一层：仅词库行=只有词库行按顺序推进，"
                        "{a|b} 这类分支仍按种子随机；整句模板=模板里的分支、数值范围也一起按顺序推进。\n"
                        "注意：只影响顺序类取值方式，随机 / 固定 / 批量都不受影响。"
                    ),
                ),
                io.Combo.Input(
                    "lora_mode",
                    options=["不使用", "固定", "目录随机", "目录批量", "目录轮转", "自定义列表"],
                    default="不使用",
                    tooltip=(
                        "LoRA 怎么挂。不使用=不挂；固定=只用「LoRA 名称」；"
                        "目录随机=每条任务从目录里随机抽；目录批量=整批共用同一组；"
                        "目录轮转=每执行一次换一组（进度持久化，重启接着轮）；"
                        "自定义列表=只挂「自定义 LoRA 列表」里写的那几个（目录与名称都不生效）。\n"
                        "注意：固定模式下目录与数量都不生效；自定义列表模式下「LoRA 目录」「LoRA 名称」"
                        "也不生效，改用「添加到列表」下拉 + 「自定义 LoRA 列表」文本框；"
                        "目录里 LoRA 不够时会按实际数量挂。"
                    ),
                ),
                io.Int.Input(
                    "lora_count",
                    default=1,
                    min=1,
                    max=10,
                    tooltip=(
                        "每条任务挂几个 LoRA（1~10，同一条内不重复）。\n"
                        "注意：数量模式=范围随机 时这个值被忽略，改用「最少个数 / 最多个数」。"
                    ),
                ),
                io.Combo.Input(
                    "lora_count_mode",
                    options=["固定", "范围随机"],
                    default="固定",
                    advanced=True,
                    tooltip=(
                        "固定=用「LoRA 数量」；范围随机=在「最少个数」~「最多个数」之间随机。\n"
                        "注意：范围随机时「LoRA 数量」不生效；最少个数大于最多个数时按最少个数算。"
                    ),
                ),
                io.Int.Input("lora_count_min", default=1, min=1, max=10, advanced=True,
                             tooltip="范围随机时的最少个数（1~10）。只在数量模式=范围随机 时生效。"),
                io.Int.Input("lora_count_max", default=1, min=1, max=10, advanced=True,
                             tooltip="范围随机时的最多个数（1~10）。只在数量模式=范围随机 时生效。"),
                io.Combo.Input(
                    "lora_dir",
                    options=lora_dirs,
                    default=LORA_ALL,
                    tooltip=(
                        "LoRA 目录（models/loras 下的子目录，含更深层），默认「（全部）」。\n"
                        "注意：只限制随机 / 批量 / 轮转的候选范围，固定模式与自定义列表模式都不看它；"
                        "换目录会刷新「LoRA 名称」清单，但不会清掉已经选好的名字。"
                    ),
                ),
                io.Combo.Input(
                    "lora_name",
                    options=lora_list,
                    default="",
                    tooltip=(
                        "固定模式要挂的 LoRA（留空=不挂）。\n"
                        "注意：只在 LoRA 模式=固定 时生效（自定义列表模式改用下面的列表，不看这里）；"
                        "清单来自当前「LoRA 目录」，换目录后已选名字如果不在新清单里，执行时按原名去找。"
                    ),
                ),
                io.Combo.Input(
                    "lora_weight_mode",
                    options=["固定", "范围随机", "多权重列表"],
                    default="固定",
                    tooltip=(
                        "LoRA 权重怎么取：固定=用「权重」；范围随机=在「权重下限」~「权重上限」之间随机；"
                        "多权重列表=按「权重列表」依次循环。\n"
                        "注意：三种模式互斥；「权重抖动」会在最终值上再叠一层随机。"
                    ),
                ),
                io.Float.Input(
                    "lora_weight",
                    default=1.0,
                    min=0.0,
                    max=2.0,
                    step=0.05,
                    tooltip="固定权重（0~2，默认 1.0）。只在权重模式=固定 时生效。",
                ),
                io.Float.Input("lora_weight_min", default=0.6, min=0.0, max=2.0, step=0.05,
                               tooltip="范围随机的下限（0~2）。只在权重模式=范围随机 时生效；大于上限时按下限算。",
                               advanced=True),
                io.Float.Input("lora_weight_max", default=1.0, min=0.0, max=2.0, step=0.05,
                               tooltip="范围随机的上限（0~2）。只在权重模式=范围随机 时生效。",
                               advanced=True),
                io.String.Input(
                    "lora_weights",
                    default="",
                    advanced=True,
                    tooltip=(
                        "多权重列表：逗号分隔，例如 0.6, 0.8, 1.0，按顺序循环取。\n"
                        "注意：只在权重模式=多权重列表 时生效；留空会退回 1.0。"
                    ),
                ),
                io.Float.Input(
                    "lora_weight_jitter",
                    default=0.0,
                    min=0.0,
                    max=1.0,
                    step=0.01,
                    advanced=True,
                    tooltip=(
                        "权重抖动：在最终权重上再加 ±该值的随机量（0~1，0=关闭），结果夹在 0~2。\n"
                        "注意：对三种权重模式都生效；范围随机时可能被顶到上下限。"
                    ),
                ),
                io.Boolean.Input(
                    "lora_trigger_switch",
                    default=True,
                    label_on="拼接触发词",
                    label_off="不拼接触发词",
                    tooltip=(
                        "是否把 LoRA 触发词拼进提示词。来源按优先级：\n"
                        "1) <同名>.trigger.txt；2) <同名>.metadata.json / .civitai.info / .json 里的训练词"
                        "（civitai.trainedWords、顶层 trainedWords、activation text，"
                        "以及 description 里「触发词：」这种明确标注的段落）；3) <同名>.txt；"
                        "4) 手动触发词；5) 动态触发词端口。\n"
                        "**不读 tags**：Civitai 的 tags 是模型属性标签（tool/moss/style…），不是提示词里的触发词，"
                        "只有 tags 的 LoRA 就是不拼任何词。\n"
                        "注意：关掉后任何来源的触发词都不会出现；同一个 LoRA 只取第一个命中的来源，"
                        "多个 LoRA 之间的触发词合并去重；"
                        "元数据文件坏了或没有可用字段会跳过并写进报告。\n"
                        "sidecar 一般都和模型放在同一个目录，按模型真实路径直接读，无需配置；"
                        "只有元数据与模型分处两地时，才需要在 user/0DAYE/lora_meta_roots.txt "
                        "里登记「元数据镜像根」。"
                    ),
                ),
                io.Combo.Input(
                    "lora_trigger_pos",
                    options=["段首", "段尾"],
                    default="段首",
                    tooltip=(
                        "触发词放在提示词段首还是段尾。只在拼接触发词开启时生效。\n"
                        "注意：<lora:…> 标签固定收在提示词末尾；选「段尾」时触发词紧挨在标签之前"
                        "（正文 …, 触发词 <lora:a:1.0>），选「段首」时触发词在最前、标签在最后，互不干扰。"
                    ),
                ),
                io.Combo.Input(
                    "lora_trigger_layout",
                    options=["整段一行", "每 LoRA 一行"],
                    default="整段一行",
                    tooltip=(
                        "触发词排版：整段一行（逗号分隔）或每个 LoRA 一行。\n"
                        "注意：多行排版会改变提示词的换行结构，对换行敏感的工作流要留意。"
                    ),
                ),
                io.String.Input(
                    "lora_trigger_sep",
                    default=", ",
                    advanced=True,
                    tooltip=(
                        "触发词与正文之间的分隔符（默认「, 」），也用于多个触发词之间的连接。\n"
                        "注意：不参与 <lora:…> 标签的拼接——标签之间、标签与正文之间固定用单个空格。"
                    ),
                ),
                io.Float.Input(
                    "lora_clip_weight",
                    default=-1.0,
                    min=-1.0,
                    max=2.0,
                    step=0.05,
                    advanced=True,
                    tooltip=(
                        "CLIP 权重：小于 0（默认 -1）表示不写，只输出 <lora:文件名:权重>；"
                        "大于等于 0 时输出 <lora:文件名:权重:CLIP权重>。\n"
                        "注意：多数模型只认一个权重，随手填会让标签含义变成两段。"
                        "标签里的名称只写文件名（不带子目录与扩展名）。"
                    ),
                ),
                io.String.Input(
                    "lora_trigger_text",
                    multiline=True,
                    default="",
                    advanced=True,
                    tooltip=(
                        "手动追加的触发词（逗号或换行分隔），会和 sidecar / 动态端口读到的触发词合并去重。\n"
                        "注意：只在拼接触发词开启时生效。"
                    ),
                ),
                io.String.Input(
                    "trigger_text",
                    optional=True,
                    force_input=True,
                    tooltip=(
                        "动态触发词端口（字符串线）：接 LoraManager 这类加载器的触发词输出；"
                        "没接线或静音时忽略。\n"
                        "注意：这条线只提供触发词，不提供 LoRA 名称与权重。"
                    ),
                ),
                io.Int.Input(
                    "lora_seed_offset",
                    default=0,
                    min=0,
                    max=999999,
                    advanced=True,
                    tooltip=(
                        "LoRA 抽取用的种子偏移（0~999999）：不动主种子就能单独换一批 LoRA。\n"
                        "注意：只影响 LoRA 抽取，不影响分支与词库行的抽取。"
                    ),
                ),
                io.Int.Input(
                    "dispatch_index",
                    default=-1,
                    min=-1,
                    max=100000,
                    advanced=True,
                    tooltip=(
                        "派发模式下要输出第几条（0 起，-1=不指定）。点面板「批量排队」时会按条自动写入。\n"
                        "注意：超出本批条数会夹到最后一条并在报告里说明；关闭派发模式时无效。"
                    ),
                ),
                io.Int.Input(
                    "dispatch_cursor",
                    default=-1,
                    min=-1,
                    max=10000000,
                    advanced=True,
                    tooltip=(
                        "本批开始时的游标位置（前端排队时写入并固定）：整批执行期间即使游标被别处推进，"
                        "这一批也不会错位。\n"
                        "注意：手工改它会让整批从指定位置开始取行。"
                    ),
                ),
                io.Boolean.Input(
                    "dispatch_mode",
                    default=False,
                    advanced=True,
                    label_on="派发模式",
                    label_off="整批输出",
                    tooltip=(
                        "开启后本节点只输出「派发序号」那一条（配合面板「批量排队」逐条发送）。\n"
                        "注意：直接单跑而不排队时只会出 1 条；关闭时整批以提示词列表输出。"
                    ),
                ),
                # 下面两个只被前端面板消费（后端只负责接收，保证控件值能随工作流保存）
                io.Boolean.Input(
                    "auto_clean_stop",
                    default=True,
                    advanced=True,
                    label_on="停止时清理剩余",
                    label_off="停止时保留剩余",
                    tooltip=(
                        "面板行为：执行被「停止 / 中断」时，自动清掉本批还没跑的任务（只删本批）。\n"
                        "注意：只对面板「批量排队」产生的那一批生效，不会碰别的节点排的队。"
                    ),
                ),
                io.Boolean.Input(
                    "auto_clean_error",
                    default=True,
                    advanced=True,
                    label_on="出错时清理剩余",
                    label_off="出错时保留剩余",
                    tooltip=(
                        "面板行为：执行报错时，自动清掉本批还没跑的任务（只删本批）。\n"
                        "注意：同上，只针对本批；想保留现场排查就关掉它。"
                    ),
                ),
                # 自定义 LoRA 列表（LoRA 模式=自定义列表 时生效）：
                # lora_add 是录入用下拉（点一项就把名字追加进 lora_custom），执行时完全不用它。
                io.Combo.Input(
                    "lora_add",
                    options=list(lora_list),
                    default="",
                    tooltip=(
                        "添加到列表：选项与「LoRA 名称」同源（models/loras 下的全部 LoRA，含子目录）。\n"
                        "点一项就把它的相对路径按原写法追加到「自定义 LoRA 列表」，"
                        "可连续点选，选完自动跳回空；已经在列表里的会跳过并提示（在文本框里删掉后可再加）。\n"
                        "注意：它只是往文本框里写一行，本身不参与执行；"
                        "只在 LoRA 模式=自定义列表 时显示。"
                    ),
                ),
                io.String.Input(
                    "lora_custom",
                    multiline=True,
                    default="",
                    tooltip=(
                        "自定义 LoRA 列表：一行（或逗号分隔）一个，写法 名字 或 名字:权重，例如\n"
                        "anime/a.safetensors:0.8\n"
                        "anime/sub/b.safetensors\n"
                        "x.safetensors:1\n"
                        "名字与「添加到列表」下拉同源：是相对 models/loras 的路径，带子目录、保留原扩展名"
                        "（如 anime/a.safetensors），执行时按这个相对路径去找 LoRA（省略扩展名、只写文件名也能查到）；"
                        "输出的 <lora:…> 标签只写文件名（去子目录、去扩展名），并统一收在提示词末尾。\n"
                        "注意：只在 LoRA 模式=自定义列表 时生效；写了 :权重 就以它为准，"
                        "没写才按「权重模式」取；数量模式=固定 按顺序取前 N 个，范围随机 随机取 N 个不重复；"
                        "列表为空=不挂 LoRA，名单里没找到的名字不会静默挂载，会写进报告。"
                    ),
                ),
            ],
            outputs=[
                io.String.Output("text", display_name="text",
                                 tooltip="第一条最终提示词（已含触发词与 LoRA 标签）。接正面提示词编码。"),
                io.String.Output("text_list", display_name="text_list", is_output_list=True,
                                 tooltip="本批全部提示词（列表）。批量时下游按列表逐条执行；单条时只有 1 项。"),
                io.String.Output("lora_list", display_name="lora_list", is_output_list=True,
                                 tooltip="每条任务对应的 LoRA 标签串（列表），与提示词列表一一对应。"
                                         "想单独使用 LoRA 语法就接它；标签只写文件名（<lora:文件名:权重>），"
                                         "不带目录与扩展名，可直接进图片元数据。"),
                io.String.Output("lora_syntax", display_name="lora_syntax",
                                 tooltip="第一条任务的 LoRA 标签串（单个字符串），用于预览或拼进固定模板。"
                                         "同样只写文件名（<lora:文件名:权重>）。"),
                io.String.Output("picked", display_name="picked",
                                 tooltip="本次命中的词库行摘要，只用来核对取到了什么（别接给模型）。"),
            ],
            description=(
                "一份模板 + 词库，一次产出多条提示词，并可给每条挂随机/轮转的 LoRA 与触发词。"
                "相当于把「通配符随机提示词 + 批量提示词脚本 + 随机 LoRA 加载器」合进一个节点："
                "词库只读本插件自己的目录（默认词库目录、插件自带 wildcards、wildcard_roots.txt 登记的路径），"
                "**不再读取任何第三方插件的词库**；批量结果可直接用提示词列表喂下游，"
                "也能点面板「批量排队」逐条送执行，停止或出错时自动清掉本批剩余任务。"
                "界面分三页：词库与取值 / LoRA / 高级与派发。"
            ),
        )

    @classmethod
    def validate_inputs(cls, add_wildcard=None):
        """接管 add_wildcard 校验：它的选项是前端按 /wildcard/tree 动态填的目录树，
        schema 里只有空串占位，内核按静态 options 做 "Value not in list" 校验会误伤。
        """
        return True

    @classmethod
    def fingerprint_inputs(cls, **kwargs):
        """缓存指纹：顺序/逐行推进/批量/轮转随游标变化，其余随模板与词库文件变化。"""
        try:
            return engine.fingerprint(**kwargs)
        except Exception:
            return float("NaN")

    @classmethod
    def execute(cls, template="", add_wildcard="",
                pick_mode="全部(批量)", seed=0, max_tasks=20, batch_source="按行",
                line_index=1, state_key=-1, max_depth=64, sequence_scope="仅词库行",
                lora_mode="不使用", lora_count=1, lora_count_mode="固定",
                lora_count_min=1, lora_count_max=1, lora_dir=LORA_ALL, lora_name="",
                lora_custom="", lora_add="",
                lora_weight_mode="固定", lora_weight=1.0, lora_weight_min=0.6,
                lora_weight_max=1.0, lora_weights="", lora_weight_jitter=0.0,
                lora_trigger_switch=True, lora_trigger_pos="段首",
                lora_trigger_layout="整段一行", lora_trigger_sep=", ",
                lora_clip_weight=-1.0, lora_trigger_text="", trigger_text=None,
                lora_seed_offset=0, dispatch_index=-1, dispatch_mode=False,
                dispatch_cursor=-1, auto_clean_stop=True, auto_clean_error=True):
        if lora_dir == LORA_ALL:
            lora_dir = ""

        res = engine.run_node(
            template=template, pick_mode=pick_mode, seed=seed,
            max_tasks=max_tasks, batch_source=batch_source, line_index=line_index,
            state_key=state_key, max_depth=max_depth, sequence_scope=sequence_scope,
            lora_mode=lora_mode, lora_count=lora_count, lora_count_mode=lora_count_mode,
            lora_count_min=lora_count_min, lora_count_max=lora_count_max,
            lora_dir=lora_dir, lora_name=lora_name, lora_custom=lora_custom,
            lora_weight_mode=lora_weight_mode, lora_weight=lora_weight,
            lora_weight_min=lora_weight_min, lora_weight_max=lora_weight_max,
            lora_weights=lora_weights, lora_weight_jitter=lora_weight_jitter,
            lora_trigger_switch=lora_trigger_switch, lora_trigger_pos=lora_trigger_pos,
            lora_trigger_layout=lora_trigger_layout, lora_trigger_sep=lora_trigger_sep,
            lora_clip_weight=lora_clip_weight, lora_trigger_text=lora_trigger_text,
            trigger_text=trigger_text, lora_seed_offset=lora_seed_offset,
            dispatch_index=dispatch_index, dispatch_mode=dispatch_mode,
            dispatch_cursor=dispatch_cursor,
        )

        # ui 必须带列表值：后端按可迭代展开，前端面板据此刷新状态行
        ui = {
            "resolved": [res["text"]],
            "picked": [res["picked"]],
            "report": [res["report"]],
        }
        return io.NodeOutput(
            res["text"], res["text_list"], res["lora_list"],
            res["lora_syntax"], res["picked"], ui=ui,
        )
