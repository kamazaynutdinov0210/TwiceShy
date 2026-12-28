"""TwiceShy as a Windows desktop app: TwiceShy.exe, or `python -m twiceshy.desktop` from the repository.

The launcher starts a database (Postgres bundled with the app, a Docker container, or a URL), then the usual
service (`twiceshy.serve`) on 127.0.0.1 only, and opens it in its own window. The Connections page, which exists
only in this mode, chooses the model provider, the payment provider and the database. The public web demo never
loads any of this."""
