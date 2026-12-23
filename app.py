"""Entry point for Vercel, which loads the FastAPI application named `app` from this file.

On your own computer use:  python -m productcrew.web.server
"""
from productcrew.web.server import create_app

app = create_app()
