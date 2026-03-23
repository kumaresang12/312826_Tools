"""ToolBase implementation for tools.rfp.generatePresentationClaudeSkills."""

from __future__ import annotations

from .claude_skills_ppt import (
    ClaudeSkillsPresentationTool,
    create_claude_skills_presentation_tool,
)

__all__ = ["ClaudeSkillsPresentationTool", "create_claude_skills_presentation_tool"]
