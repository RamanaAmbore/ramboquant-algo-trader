"""Task-family modules split out of ``backend/api/background.py``.

Import everything through ``backend.api.background`` (the facade) -- it re-exports every
name and propagates attribute writes (``mock.patch``/``monkeypatch``) into the modules.
"""
