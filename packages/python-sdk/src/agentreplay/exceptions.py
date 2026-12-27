"""Public exception hierarchy for the AgentReplay Python SDK."""

from __future__ import annotations


class AgentReplayError(Exception):
    """Base exception for explicit AgentReplay SDK configuration or usage errors."""


class ConfigurationError(AgentReplayError):
    """Raised when AgentReplay is initialized with invalid configuration."""
