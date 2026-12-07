"""TutorBird sources. TutorBird has no API or MCP server, see docs/adr/0002.

- ``ZapierTablesSource``: primary (Zaps write to Zapier Tables at 0 task cost).
- ``SheetsRelaySource``: fallback relay through Google Sheets (1 Zapier task per record).
- ``McpTutorBirdSource``: placeholder in case TutorBird ships an API or MCP server.
"""
