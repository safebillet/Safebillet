"""Point d'entrée pour l'hébergeur : `gunicorn wsgi:app`."""

from safebillet import create_app

app = create_app()
