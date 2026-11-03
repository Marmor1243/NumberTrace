"""Controlled schema 7 -> 8 migration: preflight, rehearsal from a backup, one-time activation and post-migration verification (M4c).

Nothing in the application imports this package, `nt start`/`nt restart` never run it, and the environment-variable opt-in of the
disposable-database tooling is NOT honoured here. It is only ever started by an explicit command, see `python -m app.schema_migration --help`.
"""
