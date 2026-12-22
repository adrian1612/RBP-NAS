import os

from waitress import serve

from app import create_app

app = create_app()

if __name__ == "__main__":
    serve(
        app,
        host=os.environ.get("NAS_HOST", "127.0.0.1"),
        port=int(os.environ.get("NAS_PORT", "5000")),
        threads=4,
    )
