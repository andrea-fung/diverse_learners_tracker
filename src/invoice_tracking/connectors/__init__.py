"""Connectors: adapters that implement the ports against real external systems.

Business logic never imports from here. Only the composition root (``cli.py``)
constructs connectors and passes them to services as port types.
"""
