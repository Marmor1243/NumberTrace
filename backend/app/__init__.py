"""Single source of truth for the APPLICATION version (the UI footer, /api/health and OpenAPI all read it).

Bump it here, and in frontend/package.json (a test fails if they differ). The database schema version is separate:
app.db.LATEST_VERSION.
"""

__version__ = "0.4.6"
