"""Fuzzy text matching: the only place that decides "which person does this messy text mean?".

All matching rules live in ``config/matching_rules.yaml``. Every result is a
``ParsedMatch`` with a score, a confidence bucket, the source text and the rule ID.
"""
