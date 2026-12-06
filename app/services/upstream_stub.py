"""Stub of the model upstream (dependency: the model gateway call path).

It is intentionally deterministic so the reserve -> call -> settle flow can be
tested end to end. Replace complete() with the real provider call: the contract
is (completion_text, completion_tokens).
"""
from __future__ import annotations


def complete(prompt: str, max_tokens: int) -> tuple[str, int]:
    completion_tokens = max(1, min(max_tokens, len(prompt) // 8 + 1))
    text = f"[upstream-stub] acknowledged {len(prompt)} prompt chars, produced {completion_tokens} tokens"
    return text, completion_tokens
