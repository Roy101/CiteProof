"""Server-rendered web UI (layer L5): Jinja2 templates + hand-written vanilla JS/CSS, no build
step. Engineering-tool look (ARCHITECTURE.md section 19).

The page routers live in ``views``, ``views_review`` and ``views_more``; ``api.app`` mounts them
from a fixed tuple. Pages read and change state only through ``pipeline.services`` and the
service helpers in ``pipeline`` (see the layering rules in tests/test_architecture.py).
"""
