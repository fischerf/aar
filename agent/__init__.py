"""Aar — Adaptive Action & Reasoning Agent framework."""

from agent.core.agent import Agent
from agent.core.config import AgentConfig, ProviderConfig, SafetyConfig, ToolConfig
from agent.core.guardrails import GuardrailsConfig
from agent.core.events import (
    AssistantMessage,
    ErrorEvent,
    Event,
    EventType,
    ProviderMeta,
    ReasoningBlock,
    SessionEvent,
    StopReason,
    ToolCall,
    ToolResult,
    UserMessage,
)
from agent.core.session import Session
from agent.core.state import AgentState

__version__ = "0.5.4.dev0"

__all__ = [
    "Agent",
    "AgentConfig",
    "AgentState",
    "AssistantMessage",
    "ErrorEvent",
    "Event",
    "EventType",
    "GuardrailsConfig",
    "ProviderConfig",
    "SafetyConfig",
    "ProviderMeta",
    "ReasoningBlock",
    "Session",
    "SessionEvent",
    "StopReason",
    "ToolCall",
    "ToolConfig",
    "ToolResult",
    "UserMessage",
]
