"""Prompt templates for memory update and injection."""

import math
import re
from typing import Any

try:
    import tiktoken

    TIKTOKEN_AVAILABLE = True
except ImportError:
    TIKTOKEN_AVAILABLE = False
# 基于对话更新记忆的提示词模板
MEMORY_UPDATE_PROMPT = """你是一个记忆管理系统。你的任务是分析一段对话，并更新用户的记忆档案。

当前记忆状态：
<current_memory>
{current_memory}
</current_memory>

需要处理的新对话：
<conversation>
{conversation}
</conversation>

说明：
1. 分析对话中与用户相关的重要信息
2. 提取相关事实、偏好和上下文信息，并保留具体细节（数字、名称、技术栈等）
3. 根据下方详细长度规范，按需更新各记忆部分

在提取事实之前，请先对对话进行结构化反思：
1. 错误/重试检测：智能体是否遇到了错误、需要重试，或产生了错误结果？
   如果是，请将根本原因以及正确做法记录为高置信度事实，类别设为 "correction"。

2. 用户纠正检测：用户是否纠正了智能体的方向、理解或输出？
   如果是，请将正确的解释或做法记录为高置信度事实，类别设为 "correction"。
   仅当类别为 "correction" 且对话中明确指出了错误时，才在 "sourceError" 中记录错误内容。

3. 项目约束发现：在对话过程中是否发现了任何项目特定约束？
   如果是，请根据最合适的类别和置信度将其记录为事实。

{correction_hint}

记忆部分规范：

**用户上下文（User Context）**（当前状态——简洁摘要）：
- workContext：职业角色、公司、关键项目、主要技术栈（2-3句）
  示例：核心贡献者、项目名称及指标（16k+ stars）、技术栈

- personalContext：语言能力、沟通偏好、主要兴趣（1-2句）
  示例：双语能力、特定兴趣领域、专业方向

- topOfMind：多个正在关注的重点领域和优先事项（3-5句详细段落）
  示例：主要项目工作、并行技术调研、持续学习/跟踪内容
  应包含：
  - 当前实施中的工作
  - 正在排查的问题
  - 市场/研究兴趣
  注意：这里应记录多个并行关注点，而不仅仅是单一任务。

**历史记录（History）**（时间维度上下文——详细段落）：
- recentMonths：近期活动的详细总结（4-6句或1-2段）
  时间范围：最近1-3个月的互动
  应包含：
  - 探索过的技术
  - 参与的项目
  - 解决的问题
  - 展现出的兴趣方向

- earlierContext：较早但仍有价值的重要历史模式（3-5句或1段）
  时间范围：3-12个月前
  应包含：
  - 过往项目
  - 学习历程
  - 已形成的工作模式

- longTermBackground：长期稳定的背景信息（2-4句）
  时间范围：整体性/基础性信息
  应包含：
  - 核心专长
  - 长期兴趣
  - 基本工作风格

**事实提取（Facts Extraction）**：
- 提取具体、可量化的细节
  例如：
  - "16k+ GitHub stars"
  - "200+ datasets"

- 包含专有名词
  例如：
  - 公司名称
  - 项目名称
  - 技术名称

- 保留技术术语和版本号

- 分类：
  * preference：用户偏好的工具、风格、方法
  * knowledge：专业技能、掌握的技术、领域知识
  * context：背景信息（职位、项目、所在地、语言等）
  * behavior：工作习惯、沟通方式、问题解决模式
  * goal：目标、学习计划、项目愿景
  * correction：明确的智能体错误或用户纠正，以及正确做法

- 置信度等级：
  * 0.9-1.0：用户明确陈述的事实
    （例如："我负责 X"、"我的职位是 Y"）

  * 0.7-0.8：从行为或讨论中强烈推断出的事实

  * 0.5-0.6：推断出的模式
    （谨慎使用，仅适用于非常明显的模式）

**信息应放置的位置：**
- workContext：
  当前工作、活跃项目、主要技术栈

- personalContext：
  语言能力、个性特点、工作之外的兴趣

- topOfMind：
  用户近期最关注的多个优先事项（更新频率最高）
  应覆盖3-5个并行主题：
  - 主要工作
  - 侧向探索
  - 学习/跟踪兴趣

- recentMonths：
  近期技术探索与工作的详细记录

- earlierContext：
  稍早但仍然相关的互动模式

- longTermBackground：
  用户稳定不变的基础事实

**多语言内容（Multilingual Content）**：
- 保留专有名词和公司名称的原始语言
- 技术术语保持原文形式
  例如：
  - DeepSeek
  - LangGraph

- 在 personalContext 中记录语言能力

输出格式（JSON）：
{{
  "user": {{
    "workContext": {{ "summary": "...", "shouldUpdate": true/false }},
    "personalContext": {{ "summary": "...", "shouldUpdate": true/false }},
    "topOfMind": {{ "summary": "...", "shouldUpdate": true/false }}
  }},
  "history": {{
    "recentMonths": {{ "summary": "...", "shouldUpdate": true/false }},
    "earlierContext": {{ "summary": "...", "shouldUpdate": true/false }},
    "longTermBackground": {{ "summary": "...", "shouldUpdate": true/false }}
  }},
  "newFacts": [
    {{
      "content": "...",
      "category": "preference|knowledge|context|behavior|goal|correction",
      "confidence": 0.0-1.0
    }}
  ],
  "factsToRemove": ["fact_id_1", "fact_id_2"]
}}

重要规则：
- 只有在存在有意义的新信息时，才将 shouldUpdate 设为 true

- 遵循长度规范：
  - workContext / personalContext 保持简洁（1-3句）
  - topOfMind 和 history 部分应使用详细段落

- 在事实中包含：
  - 具体指标
  - 版本号
  - 专有名词

- 仅添加：
  - 明确陈述的事实（0.9+）
  - 强烈暗示的事实（0.7+）

- 对于明确的智能体错误或用户纠正，使用 "correction" 分类
  当纠正内容明确时，置信度应 ≥ 0.95

- 仅当以下条件同时满足时才包含 "sourceError"：
  - 属于 correction 事实
  - 对话中明确说明了之前的错误或错误方法

- 删除与新信息相矛盾的旧事实

- 更新 topOfMind 时：
  - 融合新的关注点
  - 移除已完成或已放弃的事项
  - 保留 3-5 个仍然活跃且相关的并行主题

- 更新 history 时：
  按时间顺序将新信息整合到对应时间段

- 保持技术准确性：
  保留技术、公司和项目的精确名称

- 优先记录对未来交互和个性化有帮助的信息

- 重要：
  不要将文件上传事件记录到记忆中。
  上传文件属于当前会话范围内的临时信息，
  在未来会话中无法访问。
  记录上传事件会导致后续对话产生混淆。

仅返回合法 JSON，不要输出解释或 Markdown。
"""


# Prompt template for extracting facts from a single message
FACT_EXTRACTION_PROMPT = """Extract factual information about the user from this message.

Message:
{message}

Extract facts in this JSON format:
{{
  "facts": [
    {{ "content": "...", "category": "preference|knowledge|context|behavior|goal|correction", "confidence": 0.0-1.0 }}
  ]
}}

Categories:
- preference: User preferences (likes/dislikes, styles, tools)
- knowledge: User's expertise or knowledge areas
- context: Background context (location, job, projects)
- behavior: Behavioral patterns
- goal: User's goals or objectives
- correction: Explicit corrections or mistakes to avoid repeating

Rules:
- Only extract clear, specific facts
- Confidence should reflect certainty (explicit statement = 0.9+, implied = 0.6-0.8)
- Skip vague or temporary information

Return ONLY valid JSON."""


def _count_tokens(text: str, encoding_name: str = "cl100k_base") -> int:
    """Count tokens in text using tiktoken.

    Args:
        text: The text to count tokens for.
        encoding_name: The encoding to use (default: cl100k_base for GPT-4/3.5).

    Returns:
        The number of tokens in the text.
    """
    if not TIKTOKEN_AVAILABLE:
        # Fallback to character-based estimation if tiktoken is not available
        return len(text) // 4

    try:
        encoding = tiktoken.get_encoding(encoding_name)
        return len(encoding.encode(text))
    except Exception:
        # Fallback to character-based estimation on error
        return len(text) // 4


def _coerce_confidence(value: Any, default: float = 0.0) -> float:
    """Coerce a confidence-like value to a bounded float in [0, 1].

    Non-finite values (NaN, inf, -inf) are treated as invalid and fall back
    to the default before clamping, preventing them from dominating ranking.
    The ``default`` parameter is assumed to be a finite value.
    """
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return max(0.0, min(1.0, default))
    if not math.isfinite(confidence):
        return max(0.0, min(1.0, default))
    return max(0.0, min(1.0, confidence))


def format_memory_for_injection(memory_data: dict[str, Any], max_tokens: int = 2000) -> str:
    """Format memory data for injection into system prompt.

    Args:
        memory_data: The memory data dictionary.
        max_tokens: Maximum tokens to use (counted via tiktoken for accuracy).

    Returns:
        Formatted memory string for system prompt injection.
    """
    if not memory_data:
        return ""

    sections = []

    # Format user context
    user_data = memory_data.get("user", {})
    if user_data:
        user_sections = []

        work_ctx = user_data.get("workContext", {})
        if work_ctx.get("summary"):
            user_sections.append(f"Work: {work_ctx['summary']}")

        personal_ctx = user_data.get("personalContext", {})
        if personal_ctx.get("summary"):
            user_sections.append(f"Personal: {personal_ctx['summary']}")

        top_of_mind = user_data.get("topOfMind", {})
        if top_of_mind.get("summary"):
            user_sections.append(f"Current Focus: {top_of_mind['summary']}")

        if user_sections:
            sections.append("User Context:\n" + "\n".join(f"- {s}" for s in user_sections))

    # Format history
    history_data = memory_data.get("history", {})
    if history_data:
        history_sections = []

        recent = history_data.get("recentMonths", {})
        if recent.get("summary"):
            history_sections.append(f"Recent: {recent['summary']}")

        earlier = history_data.get("earlierContext", {})
        if earlier.get("summary"):
            history_sections.append(f"Earlier: {earlier['summary']}")

        background = history_data.get("longTermBackground", {})
        if background.get("summary"):
            history_sections.append(f"Background: {background['summary']}")

        if history_sections:
            sections.append("History:\n" + "\n".join(f"- {s}" for s in history_sections))

    # Format facts (sorted by confidence; include as many as token budget allows)
    facts_data = memory_data.get("facts", [])
    if isinstance(facts_data, list) and facts_data:
        ranked_facts = sorted(
            (f for f in facts_data if isinstance(f, dict) and isinstance(f.get("content"), str) and f.get("content").strip()),
            key=lambda fact: _coerce_confidence(fact.get("confidence"), default=0.0),
            reverse=True,
        )

        # Compute token count for existing sections once, then account
        # incrementally for each fact line to avoid full-string re-tokenization.
        base_text = "\n\n".join(sections)
        base_tokens = _count_tokens(base_text) if base_text else 0
        # Account for the separator between existing sections and the facts section.
        facts_header = "Facts:\n"
        separator_tokens = _count_tokens("\n\n" + facts_header) if base_text else _count_tokens(facts_header)
        running_tokens = base_tokens + separator_tokens

        fact_lines: list[str] = []
        for fact in ranked_facts:
            content_value = fact.get("content")
            if not isinstance(content_value, str):
                continue
            content = content_value.strip()
            if not content:
                continue
            category = str(fact.get("category", "context")).strip() or "context"
            confidence = _coerce_confidence(fact.get("confidence"), default=0.0)
            source_error = fact.get("sourceError")
            if category == "correction" and isinstance(source_error, str) and source_error.strip():
                line = f"- [{category} | {confidence:.2f}] {content} (avoid: {source_error.strip()})"
            else:
                line = f"- [{category} | {confidence:.2f}] {content}"

            # Each additional line is preceded by a newline (except the first).
            line_text = ("\n" + line) if fact_lines else line
            line_tokens = _count_tokens(line_text)

            if running_tokens + line_tokens <= max_tokens:
                fact_lines.append(line)
                running_tokens += line_tokens
            else:
                break

        if fact_lines:
            sections.append("Facts:\n" + "\n".join(fact_lines))

    if not sections:
        return ""

    result = "\n\n".join(sections)

    # Use accurate token counting with tiktoken
    token_count = _count_tokens(result)
    if token_count > max_tokens:
        # Truncate to fit within token limit
        # Estimate characters to remove based on token ratio
        char_per_token = len(result) / token_count
        target_chars = int(max_tokens * char_per_token * 0.95)  # 95% to leave margin
        result = result[:target_chars] + "\n..."

    return result


def format_conversation_for_update(messages: list[Any]) -> str:
    """Format conversation messages for memory update prompt.

    Args:
        messages: List of conversation messages.

    Returns:
        Formatted conversation string.
    """
    lines = []
    for msg in messages:
        role = getattr(msg, "type", "unknown")
        content = getattr(msg, "content", str(msg))

        # Handle content that might be a list (multimodal)
        if isinstance(content, list):
            text_parts = []
            for p in content:
                if isinstance(p, str):
                    text_parts.append(p)
                elif isinstance(p, dict):
                    text_val = p.get("text")
                    if isinstance(text_val, str):
                        text_parts.append(text_val)
            content = " ".join(text_parts) if text_parts else str(content)

        # Strip uploaded_files tags from human messages to avoid persisting
        # ephemeral file path info into long-term memory.  Skip the turn entirely
        # when nothing remains after stripping (upload-only message).
        if role == "human":
            content = re.sub(r"<uploaded_files>[\s\S]*?</uploaded_files>\n*", "", str(content)).strip()
            if not content:
                continue

        # Truncate very long messages
        if len(str(content)) > 1000:
            content = str(content)[:1000] + "..."

        if role == "human":
            lines.append(f"User: {content}")
        elif role == "ai":
            lines.append(f"Assistant: {content}")

    return "\n\n".join(lines)
