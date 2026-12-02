import asyncio
import os

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse

app = FastAPI(title="Sample Inventory Service", version="1.0.0")

SERVICE_MODE = os.getenv("DEFAULT_MODE", "healthy")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "inventory-service"}


@app.get("/items")
async def list_items(mode: str = Query(default=SERVICE_MODE)) -> JSONResponse:
    if mode == "slow":
        await asyncio.sleep(0.5)
    elif mode == "error":
        return JSONResponse(status_code=503, content={"status": "error", "detail": "Upstream 503"})
    return JSONResponse(
        status_code=200,
        content={
            "service": "inventory-service",
            "mode": mode,
            "items": [
                {"sku": "SKU-100", "stock": 42},
                {"sku": "SKU-200", "stock": 17},
            ],
        },
    )
