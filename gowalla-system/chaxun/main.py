"""
第三组 —— 数据服务 FastAPI 应用

端口约定：本服务监听 8080，避开第二组后端专用端口 8000。
数据来源：通过 GowallaClient 调用第二组 HTTP API（http://127.0.0.1:8000），不直连数据库。

核心业务网关：GET /api/search
- 时间 + 经纬度 bbox + 属性（user_id / location_id）组合查询；
- 时间必须 ISO8601 带时区，否则 400；bbox 经度在前；
- 网关将边界拼成 bbox，跨 180° 由 8000 后端统一查询和排序；
- 第二组异常统一转为 HTTP 502 + 可读报错；
- 统一返回 {"total_returned": N, "items": [...]}。
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from gowalla_client import GowallaAPIError, GowallaClient

from upstream_http import UpstreamConnectionError, request as upstream_request

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("third_group.main")

APP_HOST = os.getenv("APP_HOST", "127.0.0.1")
APP_PORT = int(os.getenv("APP_PORT", "8080"))


def _parse_origins(raw: str | None) -> list[str]:
    """解析逗号分隔的 CORS 白名单。"""
    default = "http://127.0.0.1:8000,http://localhost:8000,http://127.0.0.1:8080,http://localhost:8080"
    items = (raw or default).split(",")
    return [o.strip() for o in items if o.strip()]


CORS_ORIGINS = _parse_origins(os.getenv("CORS_ORIGINS"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动/关闭生命周期：初始化共享客户端，启动时做一次连通性自检（失败不阻断启动）。"""
    logger.info("第三组数据服务启动中…… 监听 %s:%s", APP_HOST, APP_PORT)
    logger.info("上游 API_BASE=%s，CORS 白名单=%s", os.getenv("API_BASE"), CORS_ORIGINS)

    app.state.client = GowallaClient()
    try:
        info = app.state.client.health()
        logger.info("第二组 API 连通性自检通过: %s", info)
    except (GowallaAPIError, Exception) as exc:  # noqa: BLE001 - 启动阶段自检不应阻断
        logger.warning("第二组 API 连通性自检失败（服务仍启动，请检查 8000 端口与 .env 密码）: %s", exc)

    yield

    logger.info("第三组数据服务关闭")


app = FastAPI(
    title="第三组 数据服务 API",
    description="基于时间 + 经纬度范围 + 属性条件的大规模签到数据查询（聚合第二组 HTTP API）",
    version="0.2.0",
    lifespan=lifespan,
)

# ===== CORS：允许本地前端（默认 8080）跨域访问 =====
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ===== 基础设施接口（非业务路由） =====
@app.get("/", tags=["meta"])
def root() -> dict:
    """服务元信息。"""
    return {
        "service": "第三组 数据服务 API",
        "version": "0.2.0",
        "status": "ok",
        "docs": "/docs",
        "upstream": os.getenv("API_BASE"),
    }


@app.get("/health", tags=["meta"])
def health() -> JSONResponse:
    """健康检查：检查本服务与第二组 API 的连通性（只读，不含业务查询）。"""
    client: GowallaClient = _get_client()
    try:
        upstream = client.health()
        return JSONResponse(
            status_code=200,
            content={"status": "ok", "upstream": upstream},
        )
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "upstream_error": str(exc)},
        )


# The dashboard uses the upstream read contracts through this gateway.
# Forward only registered GET routes and keep the caller's role.
@app.get("/api/checkins", tags=["dashboard"])
@app.get("/api/checkins/spatial", tags=["dashboard"])
@app.get("/api/locations/{lid}/users", tags=["dashboard"])
@app.get("/api/users/{uid}/time-distribution", tags=["dashboard"])
def dashboard_query(request: Request) -> Response:
    upstream = (os.getenv("API_BASE") or "http://127.0.0.1:8000").rstrip("/")
    headers = {"Accept": "application/json"}
    if authorization := request.headers.get("Authorization"):
        headers["Authorization"] = authorization

    try:
        result = upstream_request(
            "GET",
            upstream + request.url.path,
            params=request.query_params.multi_items(),
            headers=headers,
            timeout=70,
        )
    except UpstreamConnectionError as exc:
        raise HTTPException(status_code=502, detail="8000 查询服务暂不可用") from exc

    response_headers = {}
    for name in ("Content-Type", "WWW-Authenticate"):
        if name in result.headers:
            response_headers[name] = result.headers[name]
    return Response(result.content, status_code=result.status_code, headers=response_headers)


# ===== 业务路由：核心业务网关 =====

def _validate_time(value: str, name: str) -> str:
    """校验时间必须是带时区（UTC，末尾 Z）的 ISO8601，否则抛 HTTP 400。

    规则（对齐第二组契约与本组红线）：
    - 为空（如 start=）→ 400；
    - 没带时区 / 末尾不是 Z（如 2010-10-01T00:00:00、2010-10-01T00:00:00+08:00）→ 400；
    - 统一归一为大写 Z，便于上游一致识别。前端可用 JS `toISOString()` 天然输出 ...Z。
    """
    raw = (value or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail=f"{name} 不能为空，且必须为带时区的 ISO8601（末尾 Z）")

    # 红线：末尾必须以 Z / z 结尾（即显式带时区的 UTC 时刻）
    if not (raw.endswith("Z") or raw.endswith("z")):
        raise HTTPException(
            status_code=400,
            detail=f"{name} 必须带时区且以 Z 结尾（UTC），如 2010-10-19T23:55:27Z: {raw}",
        )

    # 末尾是 Z / z：再校验整体可解析，并归一为大写 Z 以便上游一致识别
    text = raw[:-1] + "+00:00"
    try:
        datetime.fromisoformat(text)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"{name} 不是合法的 ISO8601 时间: {raw}",
        ) from exc
    return raw[:-1] + "Z"


def _parse_tz_time(value: str, name: str) -> datetime:
    """已通过 _validate_time 的值，转成带时区 datetime 用于比较。"""
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    return datetime.fromisoformat(text)


def _assert_time_order(start: str, end: str) -> None:
    """区间左闭右开 [start, end)：start 必须严格早于 end，否则 400。"""
    if _parse_tz_time(start, "start") >= _parse_tz_time(end, "end"):
        raise HTTPException(
            status_code=400,
            detail=f"时间区间非法：start 必须早于 end（左闭右开 [start, end)）: start={start}, end={end}",
        )


def _assert_coords(min_lat: float, min_lon: float, max_lat: float, max_lon: float) -> None:
    """坐标合法性断言：纬度 [-90,90]、经度 [-180,180]；并校验纬度界未颠倒。"""
    if not (-180.0 <= min_lon <= 180.0) or not (-180.0 <= max_lon <= 180.0):
        raise HTTPException(status_code=400, detail="经度必须在 [-180, 180] 之间")
    if not (-90.0 <= min_lat <= 90.0) or not (-90.0 <= max_lat <= 90.0):
        raise HTTPException(status_code=400, detail="纬度必须在 [-90, 90] 之间")
    if min_lat > max_lat:
        raise HTTPException(
            status_code=400,
            detail=f"纬度界颠倒：min_lat({min_lat}) 不能大于 max_lat({max_lat})",
        )


def _get_client() -> GowallaClient:
    """取共享客户端；lifespan 未执行（如单元测试）时懒加载，保证路由可用。"""
    client = getattr(app.state, "client", None)
    if client is None:
        client = GowallaClient()
        app.state.client = client
    return client


@app.get("/api/search", tags=["search"])
def search(
    start: str = Query(..., description="区间起点（含），ISO8601 必须带时区，如 2010-10-01T00:00:00Z"),
    end: str = Query(..., description="区间终点（不含），ISO8601 必须带时区，如 2010-11-01T00:00:00Z"),
    min_lat: float = Query(..., description="南纬界 [-90, 90]"),
    min_lon: float = Query(..., description="西经界 [-180, 180]，经度在前"),
    max_lat: float = Query(..., description="北纬界 [-90, 90]"),
    max_lon: float = Query(..., description="东经界 [-180, 180]，min_lon > max_lon 表示跨 180°"),
    user_id: Optional[str] = Query(None, description="按用户等值过滤"),
    location_id: Optional[str] = Query(None, description="按地点等值过滤"),
    limit: int = Query(500, ge=1, le=2000, description="返回条数上限（1-2000），默认 500"),
) -> dict:
    """核心业务网关：时间 + 经纬度 bbox + 属性条件查询，聚合第二组 /api/checkins。

    - 时间必须带时区，否则 400；
    - bbox 经度在前；min_lon > max_lon 直接交给 8000 处理跨 180°；
    - 第二组异常转为 HTTP 502 + 可读报错；
    - 统一返回 {"total_returned": N, "items": [...]}。
    """
    start = _validate_time(start, "start")
    end = _validate_time(end, "end")
    _assert_time_order(start, end)
    _assert_coords(min_lat, min_lon, max_lat, max_lon)

    client: GowallaClient = _get_client()

    try:
        page = client.query_checkins(
            user_id=user_id,
            location_id=location_id,
            start=start,
            end=end,
            bbox=(min_lon, min_lat, max_lon, max_lat),
            limit=limit,
        )
        items = page["items"]
        if not isinstance(items, list):
            raise ValueError("上游 items 格式无效")
    except GowallaAPIError as exc:
        logger.error("第二组 API 返回错误: %s", exc)
        raise HTTPException(
            status_code=502,
            detail=f"上游第二组 API 错误（{exc.status_code}）: {exc.message}",
        ) from exc
    except UpstreamConnectionError as exc:
        logger.error("无法连接第二组 API: %s", exc)
        raise HTTPException(
            status_code=502,
            detail=f"无法连接上游第二组 API（{os.getenv('API_BASE')}）: {exc}",
        ) from exc
    except HTTPException:
        # 校验类异常原样抛出，避免被兜底误包成 502
        raise
    except Exception as exc:  # noqa: BLE001 - 兜底：任何未预期的上游异常都转为 502
        logger.exception("查询第二组 API 时发生未预期错误: %s", exc)
        raise HTTPException(
            status_code=502,
            detail=f"上游第二组 API 调用失败: {exc}",
        ) from exc

    return {"total_returned": len(items), "items": items}


# ===== 其他业务路由占位（后续按需实现） =====
# @app.get("/api/locations/{lid}/users") ...
# @app.get("/api/users/{uid}/time-distribution") ...


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host=APP_HOST, port=APP_PORT, reload=True)
