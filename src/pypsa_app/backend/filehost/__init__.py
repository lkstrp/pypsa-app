"""The file host: serves project files from its own origin, bytes only.

Imports settings, the bucket, the content store, the cache and
``workdir/paths`` and nothing from the database, models, services or the
workdir tree, so the host never learns about projects or users.
"""
