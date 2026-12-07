"""Parsers: turn raw emails and calendar events into structured, confidence-scored records.

Parsers are pure (no I/O). They find candidate text with the patterns in
``config/matching_rules.yaml`` and delegate *who* it refers to to ``matching.FuzzyMatcher``.
"""
