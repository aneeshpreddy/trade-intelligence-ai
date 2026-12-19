"""FastAPI application: migrations at startup, the feed loop in the background, the API under /api."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from tia.api.routes import router
from tia.db import init_engine
from tia.migrate import upgrade_head
from tia.services.feed import FeedEngine

logging.basicConfig(level=os.environ.get("TIA_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")

# Origins the desktop webview uses: Tauri v2 serves the bundled UI from tauri://localhost on macOS
# (http(s)://tauri.localhost on Windows); Vite serves it from localhost:1420 in development.
ALLOWED_ORIGINS = [
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
    "http://localhost:1420",
    "http://127.0.0.1:1420",
]


def create_app(start_feed: bool | None = None) -> FastAPI:
    if start_feed is None:
        start_feed = os.environ.get("TIA_DISABLE_FEED") != "1"

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        upgrade_head()
        init_engine()
        feed = FeedEngine()
        app.state.feed = feed
        if start_feed:
            feed.start()
        else:
            feed.bootstrap()
        yield
        await feed.stop()

    app = FastAPI(title="Trade Intelligence AI", version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_methods=["*"], allow_headers=["*"],
    )
    app.include_router(router)
    return app


app = create_app()
