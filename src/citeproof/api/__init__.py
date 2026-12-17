"""REST API (layer L5, optional 'api' extra): FastAPI app factory and routers under /api/v1. Binds
127.0.0.1 by default.

The application factory is :func:`citeproof.api.app.create_app`; route modules live in
:mod:`citeproof.api.routes` and call ``pipeline.services`` only.
"""
