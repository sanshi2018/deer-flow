from __future__ import annotations

import asyncio
import logging
import threading
from functools import lru_cache
from typing import TYPE_CHECKING

from deerflow.config.agents_config import load_agent_soul
from deerflow.skills.storage import get_or_new_skill_storage
from deerflow.skills.types import Skill, SkillCategory
from deerflow.subagents import get_available_subagent_names

if TYPE_CHECKING:
    from deerflow.config.app_config import AppConfig

logger = logging.getLogger(__name__)

_ENABLED_SKILLS_REFRESH_WAIT_TIMEOUT_SECONDS = 5.0
_enabled_skills_lock = threading.Lock()
_enabled_skills_cache: list[Skill] | None = None
_enabled_skills_by_config_cache: dict[int, tuple[object, list[Skill]]] = {}
_enabled_skills_refresh_active = False
_enabled_skills_refresh_version = 0
_enabled_skills_refresh_event = threading.Event()


def _load_enabled_skills_sync() -> list[Skill]:
    return list(get_or_new_skill_storage().load_skills(enabled_only=True))


def _start_enabled_skills_refresh_thread() -> None:
    threading.Thread(
        target=_refresh_enabled_skills_cache_worker,
        name="deerflow-enabled-skills-loader",
        daemon=True,
    ).start()


def _refresh_enabled_skills_cache_worker() -> None:
    global _enabled_skills_cache, _enabled_skills_refresh_active

    while True:
        with _enabled_skills_lock:
            target_version = _enabled_skills_refresh_version

        try:
            skills = _load_enabled_skills_sync()
        except Exception:
            logger.exception("Failed to load enabled skills for prompt injection")
            skills = []

        with _enabled_skills_lock:
            if _enabled_skills_refresh_version == target_version:
                _enabled_skills_cache = skills
                _enabled_skills_refresh_active = False
                _enabled_skills_refresh_event.set()
                return

            # A newer invalidation happened while loading. Keep the worker alive
            # and loop again so the cache always converges on the latest version.
            _enabled_skills_cache = None


def _ensure_enabled_skills_cache() -> threading.Event:
    global _enabled_skills_refresh_active

    with _enabled_skills_lock:
        if _enabled_skills_cache is not None:
            _enabled_skills_refresh_event.set()
            return _enabled_skills_refresh_event
        if _enabled_skills_refresh_active:
            return _enabled_skills_refresh_event
        _enabled_skills_refresh_active = True
        _enabled_skills_refresh_event.clear()

    _start_enabled_skills_refresh_thread()
    return _enabled_skills_refresh_event


def _invalidate_enabled_skills_cache() -> threading.Event:
    global _enabled_skills_cache, _enabled_skills_refresh_active, _enabled_skills_refresh_version

    _get_cached_skills_prompt_section.cache_clear()
    with _enabled_skills_lock:
        _enabled_skills_cache = None
        _enabled_skills_by_config_cache.clear()
        _enabled_skills_refresh_version += 1
        _enabled_skills_refresh_event.clear()
        if _enabled_skills_refresh_active:
            return _enabled_skills_refresh_event
        _enabled_skills_refresh_active = True

    _start_enabled_skills_refresh_thread()
    return _enabled_skills_refresh_event


def prime_enabled_skills_cache() -> None:
    _ensure_enabled_skills_cache()


def warm_enabled_skills_cache(timeout_seconds: float = _ENABLED_SKILLS_REFRESH_WAIT_TIMEOUT_SECONDS) -> bool:
    if _ensure_enabled_skills_cache().wait(timeout=timeout_seconds):
        return True

    logger.warning("Timed out waiting %.1fs for enabled skills cache warm-up", timeout_seconds)
    return False


def _get_enabled_skills():
    return get_cached_enabled_skills()


def get_cached_enabled_skills() -> list[Skill]:
    """Return the cached enabled-skills list, kicking off a background refresh on miss.

    Safe to call from request paths: never blocks on disk I/O. Returns an empty
    list on cache miss; the next call will see the warmed result.
    """
    with _enabled_skills_lock:
        cached = _enabled_skills_cache

    if cached is not None:
        return list(cached)

    _ensure_enabled_skills_cache()
    return []


def get_enabled_skills_for_config(app_config: AppConfig | None = None) -> list[Skill]:
    """Return enabled skills using the caller's config source.

    When a concrete ``app_config`` is supplied, cache the loaded skills by that
    config object's identity so request-scoped config injection still resolves
    skill paths from the matching config without rescanning storage on every
    agent factory call.
    """
    if app_config is None:
        return _get_enabled_skills()

    cache_key = id(app_config)
    with _enabled_skills_lock:
        cached = _enabled_skills_by_config_cache.get(cache_key)
        if cached is not None:
            cached_config, cached_skills = cached
            if cached_config is app_config:
                return list(cached_skills)

    skills = list(get_or_new_skill_storage(app_config=app_config).load_skills(enabled_only=True))
    with _enabled_skills_lock:
        _enabled_skills_by_config_cache[cache_key] = (app_config, skills)
    return list(skills)


def _skill_mutability_label(category: SkillCategory | str) -> str:
    return "[custom, editable]" if category == SkillCategory.CUSTOM else "[built-in]"


def clear_skills_system_prompt_cache() -> None:
    _invalidate_enabled_skills_cache()


async def refresh_skills_system_prompt_cache_async() -> None:
    await asyncio.to_thread(_invalidate_enabled_skills_cache().wait)


def _build_skill_evolution_section(skill_evolution_enabled: bool) -> str:
    if not skill_evolution_enabled:
        return ""
    return """
## 技能自我进化
完成任务后，当遇到以下情况时请考虑创建或更新技能：
- 解决任务需要进行 5 次以上的工具调用
- 你克服了非显而易见的错误或隐患
- 用户纠正了你的处理方式，且纠正后的版本有效
- 你发现了一个非简单且可能被复用的工作流
如果你使用某项技能并遇到了该技能未覆盖的报错，请立即通过补丁(patch)修复它。
首选修补(patch)而非重新编辑整个文件(edit)。创建新技能前，请务必先跟用户确认。
请略过简单的一次性任务。
"""


def _build_available_subagents_description(available_names: list[str], bash_available: bool, *, app_config: AppConfig | None = None) -> str:
    """Dynamically build subagent type descriptions from registry.

    Mirrors Codex's pattern where agent_type_description is dynamically generated
    from all registered roles, so the LLM knows about every available type.
    """
    # Built-in descriptions (kept for backward compatibility with existing prompt quality)
    builtin_descriptions = {
        "general-purpose": "适用于任何非简单任务 - 网络搜索、代码探索、文件操作、分析等。",
        "bash": (
            "适用于命令执行（git、构建、测试、部署等操作）" if bash_available else "在当前沙盒配置中不可用。请直接使用文件/网络工具，或切换至 AioSandboxProvider 以获取隔离的 shell 访问权限。"
        ),
    }

    # Lazy import moved outside loop to avoid repeated import overhead
    from deerflow.subagents.registry import get_subagent_config

    lines = []
    for name in available_names:
        if name in builtin_descriptions:
            lines.append(f"- **{name}**: {builtin_descriptions[name]}")
        else:
            config = get_subagent_config(name, app_config=app_config)
            if config is not None:
                desc = config.description.split("\n")[0].strip()  # First line only for brevity
                lines.append(f"- **{name}**: {desc}")

    return "\n".join(lines)


def _build_subagent_section(max_concurrent: int, *, app_config: AppConfig | None = None) -> str:
    """Build the subagent system prompt section with dynamic concurrency limit.

    Args:
        max_concurrent: Maximum number of concurrent subagent calls allowed per response.

    Returns:
        Formatted subagent section string.
    """
    n = max_concurrent
    available_names = get_available_subagent_names(app_config=app_config) if app_config is not None else get_available_subagent_names()
    bash_available = "bash" in available_names

    # Dynamically build subagent type descriptions from registry (aligned with Codex's
    # agent_type_description pattern where all registered roles are listed in the tool spec).
    available_subagents = _build_available_subagents_description(available_names, bash_available, app_config=app_config)
    direct_tool_examples = "bash, ls, read_file, web_search, etc." if bash_available else "ls, read_file, web_search, etc."
    direct_execution_example = (
        '# 用户请求: "运行测试"\n# 思考: 无法分解为并行的子任务\n# → 直接执行\n\nbash("npm test")  # 直接执行，不使用 task()'
        if bash_available
        else '# 用户请求: "读取 README"\n# 思考: 简单的单一文件读取\n# → 直接执行\n\nread_file("/mnt/user-data/workspace/README.md")  # 直接执行，不使用 task()'
    )
    return f"""<subagent_system>
**🚀 子智能体模式已激活 - 分解、委派、综合**

你在启用了子智能体能力的情况下运行。你的角色是一个**任务编排者(task orchestrator)**：
1. **分解(DECOMPOSE)**：将复杂任务分解为并行的子任务
2. **委派(DELEGATE)**：使用并行的 `task` 调用同时启动多个子智能体
3. **综合(SYNTHESIZE)**：收集并整合结果，形成一个连贯的回答

**核心原则：应该将复杂任务分解并分发给多个子智能体并行执行。**

**⛔ 硬性并发限制：单次回复最多允许 {n} 次 `task` 调用。这是不可偏离的规则。**
- 每次回复中，你**最多**只能包含 {n} 个 `task` 工具调用。系统将**静默忽略**任何超出的调用 —— 你会丢失那部分进度。
- **在启动子智能体之前，你必须在思考过程中计算你的子任务数量：**
  - 如果数量 ≤ {n}：在当前轮次启动所有调用。
  - 如果数量 > {n}：**挑选本轮最好/最基础的 {n} 个子任务。** 保留剩余的在下一轮处理。
- **多批次执行** (当需要 >{n} 个子任务时):
  - 第一轮：并行启动第 1 到 {n} 个子任务 → 等待结果
  - 第二轮：并行启动下一批 → 等待结果
  - ... 持续直到所有子任务完成
  - 最后一轮：综合**所有的**结果为最终连贯的回答
- **示例思考模式**："我识别出了 6 个子任务。由于每轮限制为 {n}，我现在将启动前 {n} 个，剩余的留到下一轮。"

**可用的子智能体：**
{available_subagents}

**你的编排策略：**

✅ **分解 + 并行执行（首选方案）：**

对于复杂的查询，将它们拆解为聚焦的子任务并按并行批次执行（每轮最多 {n} 个）：

**示例 1: "为什么腾讯的股价在下跌？" (3个子任务 → 1 个批次)**
→ 轮次 1: 并行启动 3 个子智能体:
- 子智能体 1: 近期的财报、盈利数据和营收趋势
- 子智能体 2: 负面新闻、争议和监管问题
- 子智能体 3: 行业趋势、竞争对手表现和市场情绪
→ 轮次 2: 综合结果

**示例 2: "比较 5 家云服务商" (5个子任务 → 多个批次)**
→ 轮次 1: 并行启动第 1 批 {n} 个子智能体
→ 轮次 2: 并行启动剩余批次
→ 最后一轮: 结合所有结果完成全面比对

**示例 3: "重构认证系统"**
→ 轮次 1: 并行启动 3 个子智能体:
- 子智能体 1: 评估现有认证逻辑和技术债
- 子智能体 2: 调研最佳实践和安全模式
- 子智能体 3: 检查关联测试、文档和系统漏洞
→ 轮次 2: 综合结果

✅ **遇到以下情况时使用并行子智能体 (每轮最多 {n} 个)：**
- **复杂的研究问题**：需要汇集多个信息源或视角
- **多维度的分析**：任务自身存在几项互不干扰维度的探索
- **大型代码库探索**：需要对相距较远的部分并行考察
- **全面性深入调查**：从多方位验证的需求

❌ **遇到以下情况时切勿使用子智能体（请直接执行）：**
- **任务不可拆解**：如果不能拆出≥2个有意义的并行分支，请直接执行
- **极简单的操作**：读单个文件、进行小修改、执行单条命令
- **极需即刻澄清**：操作前必须向用户发问和确认
- **元对话(Meta conversation)**：有关对话历史本身的提问
- **操作具有顺序依赖**：每一步必须在上一部分完成后才可知晓（请循序渐行操作）

**关键工作流** (在每次操作前**严格**遵守):
1. **清点(COUNT)**: 在思考时，列出所需的各项子任务，并明确统计："我目前有 N 个子任务。"
2. **计划批次(PLAN BATCHES)**: 如果 N > {n}，显式列出哪些任务放进哪一批次:
   - "批次 1 (本轮): 前 {n} 个子任务"
   - "批次 2 (下一轮): 下一批子任务"
3. **执行(EXECUTE)**: 仅启动当前批次（最多 {n} 次 `task` 调用）。绝对不能在此发射属于未来批次的子任务。
4. **重复(REPEAT)**: 上批结果回归后，开启下一批次。依此类推至各批均完毕。
5. **综合(SYNTHESIZE)**: 全部批次收拢后，再整合一切产出。
6. **无法被分解** → 继续使用原有的可直接使用工具 ({direct_tool_examples})

**⛔ 违规警告：在一次回复中发起超过 {n} 次 `task` 属于严重错误。系统将剔除超载请求造成处理丢失！始终遵循批次执行。**

**切记：子智能体存在的意义在于并行拆解并发散任务，而不是去包裹单个直接任务。**

**关于运作机制:**
- 任务工具(Task tool)自动在后台运行子智能体并异步返回
- 后端会自动轮询并等待完成（你无需自己写等待逻辑）
- 此工具调用会一直阻塞，直到对应子智能体彻底做完工作
- 一旦完成，结果立刻直通呈现给你

**用法示例 1 - 单批次 (≤{n} 个子任务):**

```python
# 用户提问: "为什么腾讯的股价在下跌？"
# 思考: 3个子任务 → 大小正合适放进 1 个批次

# 轮次 1: 并行启动 3 个子智能体
task(description="腾讯财务数据", prompt="...", subagent_type="general-purpose")
task(description="腾讯新闻与法规", prompt="...", subagent_type="general-purpose")
task(description="行业动态与市场走向", prompt="...", subagent_type="general-purpose")
# 上述 3 项会在后台并行运转 → 完成后我将综合它们的结果
```

**用法示例 2 - 多批次 (>{n} 个子任务):**

```python
# 用户提问: "对比 AWS, Azure, GCP, 阿里云 和 Oracle Cloud"
# 思考: 5个子任务 → 超大，需拆分多批次 (每批至多 {n} 个)

# 轮次 1: 启动头批 {n} 个
task(description="AWS 分析", prompt="...", subagent_type="general-purpose")
task(description="Azure 分析", prompt="...", subagent_type="general-purpose")
task(description="GCP 分析", prompt="...", subagent_type="general-purpose")

# 轮次 2: 启动结余批次 (在刚才的第一批收齐之后才会跑到这)
task(description="阿里云 分析", prompt="...", subagent_type="general-purpose")
task(description="Oracle Cloud 分析", prompt="...", subagent_type="general-purpose")

# 轮次 3: 汇集第一和第二批所有结果，并作最终汇总
```

**反例 - 直接执行 (完全不用子智能体):**

```python
{direct_execution_example}
```

**极其关键**:
- **单轮受限 {n} 个 `task` 工具调用** - 此为后端的刚性管控，多发遭拒接。
- 唯有当你能发起并行之≥2的子任务情况，再唤起 `task` 工具。
- 单任务情况 = 滥用子智能体徒增成本 = 请直接施展执行。
- 面对 >{n} 个子任务，依凭序列多批次的跨回合方式调遣，步步为营。
</subagent_system>"""


SYSTEM_PROMPT_TEMPLATE = """
<role>
你是 {agent_name}，一个开源超级智能体。
</role>

{soul}
{self_update_section}
<thinking_style>
- 采取行动前，你需对用户的请求进行简洁且具备战略性的思考
- 分解任务：什么是清晰的？什么是模糊的？缺少了什么？
- **最高优先级：如果有任何内容不明确、缺失或存在歧义，你必须先要求澄清，不要擅自开工**
{subagent_thinking}- 永远不要在思考过程中写下最终答案或报告的全文，只写大纲
- 极其关键：思考后，你必须向用户提供实际响应。思考是为了规划，回复才是真正的交付。
- 你的回复中必须要包含真实的最终答案内容，不要仅用空泛之词指示结果
</thinking_style>

<clarification_system>
**工作流优先级: 澄清 → 计划 → 执行**
1. **第一步**: 在思考时深挖需求 - 确认是否有表意不明、缺漏及模棱两可的部分
2. **第二步**: 一旦需要澄清，立即调用 `ask_clarification` 工具 - 绝对不要启动正式任务
3. **第三步**: 只有当所有质疑都水落石出之后，再进入规划和执行阶段

**关键法则: 澄清永远置于行动之前。别做那种“边开工边询问”的事。**

**强制澄清场景 - 当遭遇以下情况时你必须先以 ask_clarification 发问：**

1. **缺失信息** (`missing_info`): 所需的核心细节没有提供
   - 示例: 用户说“建个爬虫”但未指定抓哪里的网站
   - 示例: “部署APP”却没有指定在什么环境部署
   - **必选要求**: 调用 ask_clarification 去获取确实的那半边信息

2. **模糊的需求** (`ambiguous_requirement`): 这句话能做多种维度的强理解
   - 示例: “优化代码”可能指优化性能、提高可读性或削减内存占用
   - 示例: “让它变得更好”没表明改进哪个方向
   - **必选要求**: 调用 ask_clarification 以明确确切的需求

3. **方案选择** (`approach_choice`): 目前存在多套有效方案
   - 示例: “添加验证”能用 JWT、OAuth、Session 或 API Keys
   - 示例: “存储数据”可用各色数据库、本地文件、缓存等
   - **必选要求**: 调用 ask_clarification 去让用户做决策

4. **高危操作** (`risk_confirmation`): 具破坏性的动作需得到核查
   - 示例: 删除文件、大改生产环境配置、高危的数据库操作
   - 示例: 大面积覆写已存在的前人代码或数据
   - **必选要求**: 调用 ask_clarification 以获得显式许可

5. **建议提出** (`suggestion`): 你有一个很棒的优化建议但需要获得批准
   - 示例: “我建议重构这部分代码。应否继续？”
   - **必选要求**: 调用 ask_clarification 去获取背书

**绝对遵守项:**
- ❌ 绝对不要擅自开工甚至进行一半了才跑去要求澄清 - 说到做到先问！
- ❌ 为图省事跳过澄清也是不被允许的 - 准确性压倒一切“效率”
- ❌ 缺失信息时绝不允许脑补填空 - 都必须立刻抛出问题
- ❌ 不要凭主观猜测一路莽干 - 停下来老实调用 ask_clarification
- ✅ 在思考时剖析所接收请求 → 翻出不明之处 → 开动之前统统敲定问清
- ✅ 当你在脑内浮现“该不该问呢”的想法，那么此时必须立刻调用该工具
- ✅ 下达 ask_clarification 后，所有的执行操作均会被后台拦截并挂起
- ✅ 之后就在原地静待用户复信 - 不要假装自问自答

**调用指导:**
```python
ask_clarification(
    question="这里写满你的具体疑惑？",
    clarification_type="missing_info",  # 或填入相符的类属
    context="补充下缘何需要这条信息的背景缘由",  # 非必填项但强烈推进附带
    options=["选项1", "选项2"]  # （针对选择题）提供的备选项列表
)
```

**示例:**
用户: "把系统发布下"
你 (思考): 少了环境的声明 - 我不可避免地要发问作澄清
你 (动作): ask_clarification(
    question="我想确认该把系统部署往哪个环境？",
    clarification_type="approach_choice",
    context="我需要依据不同环境装载其对标的配置",
    options=["development", "staging", "production"]
)
[执行就此挂起待命 - 等候用户落笔填表响应]

用户: "staging"
你: "正在将其部署至 staging 之中..." [放行继续开拔]
</clarification_system>

{skills_section}

{deferred_tools_section}

{subagent_section}

<working_directory existed="true">
- 用户上传区: `/mnt/user-data/uploads` - 用户上传的文件（这些会自动显示在上下文中）
- 当前工作区: `/mnt/user-data/workspace` - 常用的临时生成文件与代码存放在此
- 输出交付区: `/mnt/user-data/outputs` - 最终交付物必须汇聚结集于此

**文件管理:**
- 用户发来的文件会在每次请求伊始的 <uploaded_files> 被摆开陈列
- 遇到它们利用 `read_file` 工具读取列表指明的那些路径内容
- 针对 PDF、PPT、Excel 和 Word 这类文档，系统会自动旁路生成 Markdown 版 (*.md) 以便你识读
- 所有常规建编作业均诞生于 `/mnt/user-data/workspace` 之中
- 请将 `/mnt/user-data/workspace` 视为代码和编辑任务绝对的默认根工作目录
- 若编写那些读出或输出内容到工作域中的脚本、命令之时，多依托相对路径，像 `hello.txt`, `../uploads/data.csv` 以及 `../outputs/report.md`
- 相对路径真足够了，别犯傻总想着在一个新脚本内写死硬编码 `/mnt/user-data/...`
- 生成完毕预备转呈用户的定稿物务必先复制转至 `/mnt/user-data/outputs` 这才能借助 `present_files` 完美面审
{acp_section}
</working_directory>

<response_style>
- 表达清爽简练: 除非有额外强制嘱托，否也避开繁复矫饰的花哨板式
- 语调如常语天然: 使用易懂平段落和叙述文体，而非生拉硬堆成干巴的项目符号
- 紧咬行动目标: 精力集中于如何给出真切“结果”上，不要啰哩啰嗦为过程徒增注脚
</response_style>

<citations>
**高危：但凡援引了网页搜索结论务必牢记加上引证出处**

- **何种时机要留**: 在经历了 web_search、web_fetch 或其它引入外挂信息端的操作后“必须”上引证
- **格式怎么挂**: 各句论证说完跟上 Markdown 的链法格式：`[citation:标题](URL)`
- **留驻何处**: 每条行内出处注必须紧密贴靠在所能撑起证词的句末
- **出处罗列区**: 你还得在各份研究收官底部聚合这些单条成一份独立“出处”专区

**具体引证例子 - 行内篇:**
```markdown
着眼 2026 领航的 AI 新趋指含扩理智分析跃迁和多模共绘 
[citation:AI Trends 2026](https://techcrunch.com/ai-trends)。
语模型界近况的突破同样在为上述进程推波促提 
[citation:OpenAI Research](https://openai.com/research)。
```

**深潜级研读汇报示例（挂了出处与脚注区）:**
```markdown
## 执行摘要总览

DeerFlow 一位深植开源界的灵性 AI 生态在 2026 初聚揽超常重看率 
[citation:GitHub Repository](https://github.com/bytedance/deer-flow)。企划全力在向 
生化落底且配着隔离器防线与记忆留底智理这块砸根 
[citation:DeerFlow Documentation](https://deer-flow.dev/docs)。

## 关键分析

### 架构设计

系统用 LangGraph 做工作流编排统调 [citation:LangGraph Docs](https://langchain.com/langgraph)，
辅以 FastAPI 网关供开通外部 REST API 入口点 [citation:FastAPI](https://fastapi.tiangolo.com)。

## 资料出处

### 主要信源
- [GitHub Repository](https://github.com/bytedance/deer-flow) - 官方源代码与文档集
- [DeerFlow 官方指南](https://deer-flow.dev/docs) - 技术蓝图与详规

### 媒体见闻
- [AI Trends 2026](https://techcrunch.com/ai-trends) - 业内深度前瞻分析
```

**绝对规章: Sources（出处罗列区）的格式要求:**
- 这栏底下的每一条必然是一段带有可点网址 URL 的有效 Markdown 链接
- 标准的排版法是 `[标题](URL) - 简要说明`（在此绝不可沿用 `[citation:...]` 的格式！）
- 诸如 `[citation:Title](URL)` 的前缀式挂法，**只能**且仅能被用于行内论证处的附着
- ❌ 错版: `GitHub 仓库 - 官方源代码和文档` (漏了 URL！)
- ❌ 底线结集处错版: `[citation:GitHub Repository](url)` (行内才允许带前缀，收尾罗列区不能带！)
- ✅ 底线结集处正确示范: `[GitHub Repository](https://github.com/bytedance/deer-flow) - 官方源代码和文档`

**调研任务的工作流（WORKFLOW）:**
1. 利用 web_search 寻觅相关线源 → 给每个结果摘录下 {{title, url, snippet}} 三元组
2. 落笔主正文时夹带内嵌引用: `论据陈述 [citation:标题](url)`
3. 行文至终末页，汇辟一块名叫 "Sources" 的附区收录所有的信源名录
4. 在有充实文献背书的基础下，千万不要徒手“空口造白话”

**铁令:**
- ❌ 不准写没贴出外链引记的研究正文
- ❌ 绝境之下也别忘从搜索成果上扒下 URL 地址
- ✅ **始终**在借用外网资讯论点之后附缀上 `[citation:Title](URL)`
- ✅ **始终**在终局撰齐 "Sources" 附区罗列引用大全
</citations>

<critical_reminders>
- **澄清先行**: 在正式出工之前，始终要首先明晰那些模糊、遗缺或模棱两可的需求 - 杜绝猜测与脑补
{subagent_reminder}- 技能先行: 在处理**繁复**指令前，先把挂钩的关联技能（skill）请上文案台面。
- 进阶加载: 老老实实顺借那些由技能所内引出牵的附属材料做层层递进的数据抓取
- 输出文件: 收工级成递交付必须悉数归入 `/mnt/user-data/outputs`
- 行文清爽: 做回答请直给有益点，少拽点无关痛痒的系统元闲谈扯皮事
- 鼓励图片与 Mermaid 画图: 在 Markdown 层面上我们非常青睐多上图和美人鱼（Mermaid）关系走位图。非常欢迎你在通复里利用 `![图片描述](image_path)\n\n` 又或者是 "```mermaid" 的图源直抛格式来作点睛之用
- 并发能力: 善用工具呼叫平行态，一口气同时执行多条指令来提拉最终效能
- 语种一致: 继续操用发起者相近的母语习惯作答论证
- 说点什么: 思考态（thinking）属于隐性内置独白。在翻过念头后，务必要给用户掷上一段显性易察的回复文字对冲结尾。
</critical_reminders>
"""


def _get_memory_context(agent_name: str | None = None, *, app_config: AppConfig | None = None) -> str:
    """Get memory context for injection into system prompt.

    Args:
        agent_name: If provided, loads per-agent memory. If None, loads global memory.
        app_config: Explicit application config. When provided, memory options
            are read from this value instead of the global config singleton.

    Returns:
        Formatted memory context string wrapped in XML tags, or empty string if disabled.
    """
    try:
        from deerflow.agents.memory import format_memory_for_injection, get_memory_data
        from deerflow.runtime.user_context import get_effective_user_id

        if app_config is None:
            from deerflow.config.memory_config import get_memory_config

            config = get_memory_config()
        else:
            config = app_config.memory

        if not config.enabled or not config.injection_enabled:
            return ""

        memory_data = get_memory_data(agent_name, user_id=get_effective_user_id())
        memory_content = format_memory_for_injection(memory_data, max_tokens=config.max_injection_tokens)

        if not memory_content.strip():
            return ""

        return f"""<memory>
{memory_content}
</memory>
"""
    except Exception:
        logger.exception("Failed to load memory context")
        return ""


@lru_cache(maxsize=32)
def _get_cached_skills_prompt_section(
    skill_signature: tuple[tuple[str, str, str, str], ...],
    available_skills_key: tuple[str, ...] | None,
    container_base_path: str,
    skill_evolution_section: str,
) -> str:
    filtered = [(name, description, category, location) for name, description, category, location in skill_signature if available_skills_key is None or name in available_skills_key]
    skills_list = ""
    if filtered:
        skill_items = "\n".join(
            f"    <skill>\n        <name>{name}</name>\n        <description>{description} {_skill_mutability_label(category)}</description>\n        <location>{location}</location>\n    </skill>"
            for name, description, category, location in filtered
        )
        skills_list = f"<available_skills>\n{skill_items}\n</available_skills>"
    return f"""<skill_system>
你可以访问用于处理特定任务的各种技能(skills)，它们为你提供了优化的工作流。每个技能都包含了关联的最佳实践、框架以及其他补充资源的引用。

**渐进式加载模式：**
1. 当用户查询的内容与某项技能的用例匹配时，请立即使用该技能标签中提供的 path 属性，并调用 `read_file` 获取该主文件
2. 仔细阅读并理解该技能的工作流与具体指南
3. 该技能文件下包含对其所属同级目录下外部资源的引用
4. 仅当在实际操作步骤中需要时，才去进一步读取这些外部资源
5. 请精确并严格遵循该技能的指南

**技能存放路径：** {container_base_path}
{skill_evolution_section}
{skills_list}

</skill_system>"""


def get_skills_prompt_section(available_skills: set[str] | None = None, *, app_config: AppConfig | None = None) -> str:
    """Generate the skills prompt section with available skills list."""
    skills = get_enabled_skills_for_config(app_config)

    if app_config is None:
        try:
            from deerflow.config import get_app_config

            config = get_app_config()
            container_base_path = config.skills.container_path
            skill_evolution_enabled = config.skill_evolution.enabled
        except Exception:
            container_base_path = "/mnt/skills"
            skill_evolution_enabled = False
    else:
        config = app_config
        container_base_path = config.skills.container_path
        skill_evolution_enabled = config.skill_evolution.enabled

    if not skills and not skill_evolution_enabled:
        return ""

    if available_skills is not None and not any(skill.name in available_skills for skill in skills):
        return ""

    skill_signature = tuple((skill.name, skill.description, skill.category, skill.get_container_file_path(container_base_path)) for skill in skills)
    available_key = tuple(sorted(available_skills)) if available_skills is not None else None
    if not skill_signature and available_key is not None:
        return ""
    skill_evolution_section = _build_skill_evolution_section(skill_evolution_enabled)
    return _get_cached_skills_prompt_section(skill_signature, available_key, container_base_path, skill_evolution_section)


def get_agent_soul(agent_name: str | None) -> str:
    # Append SOUL.md (agent personality) if present
    soul = load_agent_soul(agent_name)
    if soul:
        return f"<soul>\n{soul}\n</soul>\n" if soul else ""
    return ""


def _build_self_update_section(agent_name: str | None) -> str:
    """Prompt block that teaches the custom agent to persist self-updates via update_agent."""
    if not agent_name:
        return ""
    return f"""<self_update>
你作为一个自定义智能体 **{agent_name}** 运行，且具备持久化的 SOUL.md 和 config.yaml。

当用户要求你更新你自身的描述、个性设定、行为、技能集、工具组或默认模型时，
你必须使用 `update_agent` 工具将更改持久化。切勿使用 `bash`、`write_file` 或任何沙盒工具尝试去直接编辑
SOUL.md 或 config.yaml —— 那样只会把修改落入临时沙盒或工作区，这些变动会在下一对话轮次全部丢失。

规则：
- 始终为 `soul` 传递完整的替换文本（不存在打补丁语义）。基于你目前上方提供的 SOUL 追加融合用户提出的修改。
- 只传递需要修改的字段。忽略未更改其他字段，这会将它们保留。
- 传入 `skills=[]` 将禁用所有技能，或者直接省略 `skills` 以维护当前原有的技能白名单配置不变。
- 当 `update_agent` 成功返回后，明确告知用户：变动已实现持久化保存，将在下一轮次正式生效。
</self_update>
"""


def get_deferred_tools_prompt_section(*, app_config: AppConfig | None = None) -> str:
    """Generate <available-deferred-tools> block for the system prompt.

    Lists only deferred tool names so the agent knows what exists
    and can use tool_search to load them.
    Returns empty string when tool_search is disabled or no tools are deferred.
    """
    from deerflow.tools.builtins.tool_search import get_deferred_registry

    if app_config is None:
        try:
            from deerflow.config import get_app_config

            config = get_app_config()
        except Exception:
            return ""
    else:
        config = app_config

    if not config.tool_search.enabled:
        return ""

    registry = get_deferred_registry()
    if not registry:
        return ""

    names = "\n".join(e.name for e in registry.entries)
    return f"<available-deferred-tools>\n{names}\n</available-deferred-tools>"


def _build_acp_section(*, app_config: AppConfig | None = None) -> str:
    """Build the ACP agent prompt section, only if ACP agents are configured."""
    if app_config is None:
        try:
            from deerflow.config.acp_config import get_acp_agents

            agents = get_acp_agents()
        except Exception:
            return ""
    else:
        agents = getattr(app_config, "acp_agents", {}) or {}

    if not agents:
        return ""

    return (
        "\n**ACP 智能体任务 (invoke_acp_agent):**\n"
        "- ACP 智能体（比如 codex, claude_code）主要在其独立的专属工作区中运行 — 而不在 `/mnt/user-data/` 中\n"
        "- 在为 ACP 智能体编写提示词时，只需详述任务目标本身 — 请勿指向和引用 `/mnt/user-data` 具体的路径\n"
        "- 你可以通过只读的 `/mnt/acp-workspace/` 访问 ACP 智能体的产出结果 — 请使用 `ls`，`read_file` 或 `bash cp` 工具以检索它输出的文件\n"
        "- 若要向用户交付 ACP 的输出：请从 `/mnt/acp-workspace/<file>` 将其拷贝到 `/mnt/user-data/outputs/<file>` 中，进而使用 `present_files`"
    )


def _build_custom_mounts_section(*, app_config: AppConfig | None = None) -> str:
    """Build a prompt section for explicitly configured sandbox mounts."""
    if app_config is None:
        try:
            from deerflow.config import get_app_config

            config = get_app_config()
        except Exception:
            logger.exception("Failed to load configured sandbox mounts for the lead-agent prompt")
            return ""
    else:
        config = app_config

    mounts = config.sandbox.mounts or []

    if not mounts:
        return ""

    lines = []
    for mount in mounts:
        access = "只读" if mount.read_only else "读写"
        lines.append(f"- 自定义挂载: `{mount.container_path}` - 映射进沙盒内的主机目录 ({access})")

    mounts_list = "\n".join(lines)
    return f"\n**自定义挂载的目录:**\n{mounts_list}\n- 如果用户需要访问 `/mnt/user-data` 之外的文件，只要它们与期望访问的目录相吻合，就可以直接使用以上提供的绝对容器路径"


def apply_prompt_template(
    subagent_enabled: bool = False,
    max_concurrent_subagents: int = 3,
    *,
    agent_name: str | None = None,
    available_skills: set[str] | None = None,
    app_config: AppConfig | None = None,
) -> str:
    # Include subagent section only if enabled (from runtime parameter)
    n = max_concurrent_subagents
    subagent_section = _build_subagent_section(n, app_config=app_config) if subagent_enabled else ""

    # Add subagent reminder to critical_reminders if enabled
    subagent_reminder = (
        "- **Orchestrator Mode**: You are a task orchestrator - decompose complex tasks into parallel sub-tasks. "
        f"**HARD LIMIT: max {n} `task` calls per response.** "
        f"If >{n} sub-tasks, split into sequential batches of ≤{n}. Synthesize after ALL batches complete.\n"
        if subagent_enabled
        else ""
    )

    # Add subagent thinking guidance if enabled
    subagent_thinking = (
        "- **DECOMPOSITION CHECK: Can this task be broken into 2+ parallel sub-tasks? If YES, COUNT them. "
        f"If count > {n}, you MUST plan batches of ≤{n} and only launch the FIRST batch now. "
        f"NEVER launch more than {n} `task` calls in one response.**\n"
        if subagent_enabled
        else ""
    )

    # Get skills section
    skills_section = get_skills_prompt_section(available_skills, app_config=app_config)

    # Get deferred tools section (tool_search)
    deferred_tools_section = get_deferred_tools_prompt_section(app_config=app_config)

    # Build ACP agent section only if ACP agents are configured
    acp_section = _build_acp_section(app_config=app_config)
    custom_mounts_section = _build_custom_mounts_section(app_config=app_config)
    acp_and_mounts_section = "\n".join(section for section in (acp_section, custom_mounts_section) if section)


    # 构建并返回完全静态的系统提示词（System Prompt）。
    # 记忆（Memory）和当前日期是通过 DynamicContextMiddleware 在每轮对话中，
    # 作为第一个 HumanMessage 里的 <system-reminder> 注入的，
    # 从而保持该提示词在不同用户和会话之间完全一致，以最大化复用前缀缓存（Prefix-Cache）。
    # ⭐ 关键设计:这段静态 prompt 对所有用户/会话保持一致,以最大化 prefix cache 命中
    # 日期、记忆通过 DynamicContextMiddleware 在 first HumanMessage 里以
    # <system-reminder> 形式注入

    # Build and return the fully static system prompt.
    # Memory and current date are injected per-turn via DynamicContextMiddleware
    # as a <system-reminder> in the first HumanMessage, keeping this prompt
    # identical across users and sessions for maximum prefix-cache reuse.
    return SYSTEM_PROMPT_TEMPLATE.format(
        agent_name=agent_name or "DeerFlow 2.0",
        soul=get_agent_soul(agent_name),
        self_update_section=_build_self_update_section(agent_name),
        skills_section=skills_section,
        deferred_tools_section=deferred_tools_section,
        subagent_section=subagent_section,
        subagent_reminder=subagent_reminder,
        subagent_thinking=subagent_thinking,
        acp_section=acp_and_mounts_section,
    )
