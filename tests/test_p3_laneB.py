"""Focused tests for #17600 Lane B: concise narrowed chat/action/pane guidance (view auto-repair removed)."""
from __future__ import annotations

from marquis.agent import build_system_prompt


def test_system_prompt_guides_concise_chat_fixed_actions_and_split_panes() -> None:
    prompt = build_system_prompt()
    assert "include_confidence" in prompt
    assert "include_reason" in prompt
    assert "extract_fields" in prompt
    assert "sample_frames" in prompt
    assert "open_panes" in prompt
    assert "select_row" in prompt
    assert "do not dump full tables or transcripts" in prompt

    # Custom-view and custom-action authoring instructions were removed.
    for removed in ("auto_repair", "<h1>", "commit_view", "commit_action", "read_view", "get_elements", "get_tools"):
        assert removed not in prompt
