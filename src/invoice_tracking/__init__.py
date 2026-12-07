"""invoice_tracking: invoice and staff-payment tracker for a TutorBird-based tutoring business.

Layers (see README.md and docs/adr/0001):

- ``domain``: pure models and schedule maths. No I/O.
- ``ports``: Protocols that business logic depends on.
- ``connectors``: adapters implementing ports (Zapier Tables, Gmail, EventKit).
- ``parsers`` / ``matching``: turn messy text into structured, confidence-scored records.
- ``storage``: the SQLite single source of truth.
- ``services``: sync, reconciliation, reminders. Depend on ports only.
- ``notifications``: reminder email content.
- ``dashboard``: read-mostly Streamlit UI.
"""

__version__ = "0.1.0"
