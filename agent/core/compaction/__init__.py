"""Context compaction for long sessions.

Provides LLM-based summarization of older conversation messages so that
context stays within the model's window without simply dropping history.
"""

from agent.core.compaction.compaction import (
    CompactionResult,
    compact_session,
    context_scale,
    effective_keep_recent,
    estimate_context_tokens,
    estimate_event_tokens,
    estimate_message_tokens,
    estimate_overhead_tokens,
    estimate_session_context,
    find_event_cut_point,
    generate_summary,
    generate_summary_in_conversation,
    latest_step_boundary,
    request_messages,
    should_compact,
    step_boundaries,
)
from agent.core.compaction.utils import (
    SUMMARIZATION_SYSTEM_PROMPT,
    FileOperations,
    compute_file_lists,
    create_file_ops,
    extract_file_ops_from_message,
    fit_conversation,
    format_file_operations,
    serialize_conversation,
)

__all__ = [
    "CompactionResult",
    "FileOperations",
    "SUMMARIZATION_SYSTEM_PROMPT",
    "compact_session",
    "compute_file_lists",
    "context_scale",
    "create_file_ops",
    "effective_keep_recent",
    "estimate_context_tokens",
    "estimate_event_tokens",
    "estimate_message_tokens",
    "estimate_overhead_tokens",
    "estimate_session_context",
    "extract_file_ops_from_message",
    "find_event_cut_point",
    "fit_conversation",
    "format_file_operations",
    "generate_summary",
    "generate_summary_in_conversation",
    "latest_step_boundary",
    "request_messages",
    "serialize_conversation",
    "should_compact",
    "step_boundaries",
]
