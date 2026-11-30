"""
第三组 —— 第二组 Gowalla HTTP API 客户端封装

职责：
1. 自动登录并缓存 Bearer Token（有效期 3600s）；
2. 到期前 60s 主动刷新 Token；
3. 收到 401 时自动重登一次并重试一次；
4. 对 checkins 查询做参数校验（bbox 经度在前、坐标范围断言）；
5. 提供游标自动翻页 query_all()。

约定（来自《第三组接入第二组API开发对接说明》）：
- base 固定 http://127.0.0.1:8000，不直连数据库；
- 时间必须 ISO8601 带时区，区间左闭右开 [start, end)；
- bbox 顺序：min_lon,min_lat,max_lon,max_lat（经度在前）；
- 分页使用 keyset 游标（cursor / next_cursor）。

当前阶段仅实现骨架（登录 / 刷新 / 基础查询），不含业务路由逻辑。
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Iterable, Optional

from upstream_http import HttpResponse, request

logger = logging.getLogger("gowalla_client")

# Token 提前刷新阈值（秒）
TOKEN_REFRESH_MARGIN = 60


class GowallaAPIError(RuntimeError):
    """第二组 API 返回的可读错误（非 2xx）。"""

    def __init__(self, status_code: int, message: str, *, params: Optional[dict] = None):
        self.status_code = status_code
        self.message = message
        self.params = params or {}
        super().__init__(f"[{status_code}] {message}")

    def to_dict(self) -> dict:
        return {"status_code": self.status_code, "message": self.message, "params": self.params}


class GowallaClient:
    """第二组 API 客户端（自动登录 + Token 刷新 + 游标翻页）。"""

    def __init__(
        self,
        base: Optional[str] = None,
        user: Optional[str] = None,
        pwd: Optional[str] = None,
        timeout: int = 30,
    ):
        self.base = (base or os.getenv("API_BASE") or "http://127.0.0.1:8000").rstrip("/")
        self.user = user or os.getenv("VIEWER_USER") or "viewer"
        self.pwd = pwd or os.getenv("VIEWER_PASS") or ""

        self.timeout = timeout
        self.token: Optional[str] = None
        self.expire_at: float = 0.0

    # ---------- 鉴权 ----------
    def _login(self) -> None:
        """POST /api/login 换取 Bearer Token，并记录过期时间。"""
        url = f"{self.base}/api/login"
        logger.info("登录第二组 API: %s (user=%s)", url, self.user)
        resp = request(
            "POST",
            url,
            json_body={"username": self.user, "password": self.pwd},
            timeout=10,
        )
        if not resp.ok:
            raise GowallaAPIError(
                resp.status_code,
                f"登录失败: {self._read_error(resp)}",
                params={"username": self.user},
            )
        data = resp.json()
        self.token = data.get("access_token")
        if not self.token:
            raise GowallaAPIError(500, "登录响应中缺少 access_token")
        self.expire_at = time.time() + float(data.get("expires_in", 3600))
        logger.info("登录成功，token 有效期 %ss，role=%s", data.get("expires_in"), data.get("role"))

    def _ensure_token(self) -> None:
        """无 token 或临近过期则重新登录。"""
        if not self.token or time.time() >= self.expire_at - TOKEN_REFRESH_MARGIN:
            self._login()

    def _headers(self) -> dict:
        self._ensure_token()
        return {"Authorization": f"Bearer {self.token}"}

    # ---------- 通用请求 ----------
    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict] = None,
        retry_on_401: bool = True,
    ) -> Any:
        """统一请求入口：401 时重登一次并重试一次；其余错误转为 GowallaAPIError。"""
        url = f"{self.base}{path}"
        started = time.time()
        resp = request(
            method,
            url,
            params=params,
            headers=self._headers(),
            timeout=self.timeout,
        )

        if resp.status_code == 401 and retry_on_401:
            logger.warning("收到 401，Token 可能过期，重新登录后重试一次")
            self.token = None
            return self._request(method, path, params=params, retry_on_401=False)

        elapsed_ms = int((time.time() - started) * 1000)
        if not resp.ok:
            logger.error("请求失败 %s %s params=%s status=%s 耗时=%sms",
                         method, path, params, resp.status_code, elapsed_ms)
            raise GowallaAPIError(resp.status_code, self._read_error(resp), params=params or {})

        logger.debug("请求成功 %s %s params=%s 耗时=%sms", method, path, params, elapsed_ms)
        try:
            return resp.json()
        except ValueError:
            return resp.text

    @staticmethod
    def _read_error(resp: HttpResponse) -> str:
        """把第二组返回的错误体转成可读文本。"""
        try:
            data = resp.json()
            if isinstance(data, dict):
                return data.get("detail") or data.get("message") or str(data)
            return str(data)
        except ValueError:
            return (resp.text or "").strip() or resp.reason or "未知错误"

    # ---------- 业务接口 ----------
    def health(self) -> dict:
        """轻量连通性自检（尝试登录 + 请求 openapi）。"""
        self._ensure_token()
        return {"api_base": self.base, "token_ok": bool(self.token)}

    def query_checkins(
        self,
        *,
        user_id: Optional[str] = None,
        location_id: Optional[str] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
        bbox: Optional[Iterable[float]] = None,
        limit: int = 500,
        cursor: Optional[str] = None,
        include_deleted: bool = False,
    ) -> dict:
        """GET /api/checkins —— 时间 + 空间 + 属性条件查询（单页）。

        bbox: (min_lon, min_lat, max_lon, max_lat)，经度在前；min_lon > max_lon 表示跨 180°。
        """
        params: dict[str, Any] = {}
        if user_id is not None:
            params["user_id"] = str(user_id)
        if location_id is not None:
            params["location_id"] = str(location_id)
        if start:
            params["start"] = start
        if end:
            params["end"] = end

        if bbox is not None:
            box = list(bbox)
            if len(box) != 4:
                raise ValueError("bbox 必须是 4 个值: (min_lon, min_lat, max_lon, max_lat)")
            min_lon, min_lat, max_lon, max_lat = (float(v) for v in box)
            # 坐标范围断言，防经纬度对调
            assert -180 <= min_lon <= 180 and -180 <= max_lon <= 180, "经度必须在 [-180, 180]"
            assert -90 <= min_lat <= 90 and -90 <= max_lat <= 90, "纬度必须在 [-90, 90]"
            params["bbox"] = f"{min_lon},{min_lat},{max_lon},{max_lat}"

        params["limit"] = int(limit)
        if cursor:
            params["cursor"] = cursor
        if include_deleted:
            params["include_deleted"] = "true"

        return self._request("GET", "/api/checkins", params=params)

    def query_all(
        self,
        *,
        user_id: Optional[str] = None,
        location_id: Optional[str] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
        bbox: Optional[Iterable[float]] = None,
        limit: int = 1000,
        include_deleted: bool = False,
        max_items: Optional[int] = None,
    ) -> list:
        """自动游标翻页，返回全部 items（可选 max_items 截断做保护）。"""
        cursor: Optional[str] = None
        out: list = []
        while True:
            data = self.query_checkins(
                user_id=user_id,
                location_id=location_id,
                start=start,
                end=end,
                bbox=bbox,
                limit=limit,
                cursor=cursor,
                include_deleted=include_deleted,
            )
            items = data.get("items", [])
            out.extend(items)
            if max_items is not None and len(out) >= max_items:
                return out[:max_items]
            if not data.get("has_more") or not data.get("next_cursor"):
                break
            cursor = data["next_cursor"]
        return out


if __name__ == "__main__":
    # 冒烟自测：python gowalla_client.py
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    client = GowallaClient()
    print("连通性:", client.health())
    rows = client.query_all(
        start="2010-10-01T00:00:00Z",
        end="2010-11-01T00:00:00Z",
        bbox=(-98.0, 29.0, -97.0, 31.0),
        limit=1000,
        max_items=5000,
    )
    print("命中（截断至 5000）:", len(rows))
