from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from .main import create_app
from .settings import Settings


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Start the media gallery server. Unset options fall back to SITE_* env vars / .env. "
                    "Libraries, folders and everything else are configured in the Admin workspace.",
    )
    parser.add_argument("--mongodb-url", type=str, help="MongoDB connection URL")
    parser.add_argument("-d", "--database-name", type=str, help="MongoDB database name")
    parser.add_argument("-p", "--port", type=int, help="Port to listen on")
    parser.add_argument("--host", type=str, default="0.0.0.0", help="Interface to bind")
    parser.add_argument("--allowed-root", dest="allowed_roots", type=Path, action="append",
                        help="Only let libraries and folder settings use folders inside this one (repeatable; default: any folder)")
    parser.add_argument("--no-worker", dest="run_worker", action="store_const", const=False,
                        help="Don't run jobs in this process (use `python -m apps.worker`)")
    opts = vars(parser.parse_args())
    host = opts.pop("host")
    settings = Settings(**{f"site_{k}": v for k, v in opts.items() if v is not None})
    uvicorn.run(create_app(settings), host=host, port=settings.site_port)


if __name__ == "__main__":
    main()
