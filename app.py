"""小人书坊：本地运行的连环画生产平台。"""
import os
import sys

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import artifacts, brand, store  # noqa: E402
from web.routes import router  # noqa: E402

store.init_db()
BASE = os.path.dirname(os.path.abspath(__file__))

app = FastAPI(title=brand.name(), version="1.0")
app.include_router(router)
app.mount("/static", StaticFiles(directory=os.path.join(BASE, "web", "static")), name="static")
app.mount("/output", StaticFiles(directory=store.OUTPUT_DIR), name="output")


def _sync_brand():
    """品牌名变了（改名/换字），把所有已完成作品的成品自动重合成一遍。"""
    cur = brand.signature()
    row = store.row("SELECT value FROM settings WHERE key='brand_sig'")
    if row and row["value"] == cur:
        return
    ids = artifacts.rebuild_all_done()
    store.execute("INSERT INTO settings(key,value) VALUES('brand_sig',?) "
                  "ON CONFLICT(key) DO UPDATE SET value=?", (cur, cur))
    if ids:
        print(f"  品牌更新，已重新合成 {len(ids)} 部作品：{ids}")


_sync_brand()


@app.middleware("http")
async def no_cache_api(request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith(("/api/", "/output/")):
        # 成品与单页图每画一次就被重写，必须禁缓存，否则浏览器/内嵌预览会拿旧图
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        resp.headers["Pragma"] = "no-cache"
    return resp


@app.exception_handler(Exception)
async def on_error(request, exc):
    return JSONResponse({"error": str(exc)[:300]}, status_code=500)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"\n  {brand.name()}已启动 → http://127.0.0.1:{port}\n")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
