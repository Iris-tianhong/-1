"""
第三组 —— 第二组 API 的本地 Mock（仅用于联调，不连数据库）

监听端口：8000（与 main.py 的 API_BASE 对齐）
依赖：仅 Python 标准库（无需 pip install）

实现的接口：
- POST /api/login            → 返回假 token（access_token / expires_in / role）
- GET  /api/checkins         → 按 start/end/bbox/limit/cursor 返回 20~50 条假数据
- GET  /api/openapi          → 假的服务元信息（便于健康检查）
- GET  /                      → 运行信息

便于验证网关行为的调试接口（无需鉴权）：
- POST /_mock/state  {"fail": true|false}   让 /api/checkins 返回 500，用于验证网关 502 容错
- GET  /_mock/stats                            返回收到过的 /api/checkins 请求列表（含 bbox），
                                               用于肉眼确认「跨 180° 拆分」确实发出了两段请求

数据字段：user_id, checkin_id, checkin_time_utc, latitude, longitude, location_id
分页：items 内按 cursor 偏移切片，has_more / next_cursor 与真实契约一致（网关 query_all 依赖它终止翻页）。

启动：python mock_server.py            （默认 127.0.0.1:8000）
      python mock_server.py --port 8000 --host 127.0.0.1
"""

from __future__ import annotations

import argparse
import json
import random
import zlib
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

MOCK_TOKEN = "mock-token-for-local-dev"
CHECKINS_LOG: list[dict] = []
STATE = {"fail": False}


# ---------- 工具函数 ----------
def _parse_iso(text: str | None) -> datetime | None:
    if not text:
        return None
    raw = text.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _to_utc_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_items(bbox: tuple[float, float, float, float], start: str | None, end: str | None,
                 limit: int, cursor: int, seed_key: str) -> tuple[list[dict], bool, str | None]:
    """按固定种子生成 20~50 条假数据，按 cursor 偏移分页。"""
    min_lon, min_lat, max_lon, max_lat = bbox
    # 模拟 8000 对单次跨 180° bbox 查询的响应
    lon_spans = [(min_lon, max_lon)] if min_lon <= max_lon else [(min_lon, 180.0), (-180.0, max_lon)]

    seed = zlib.crc32(seed_key.encode("utf-8"))
    total = random.Random(seed).randint(20, 50)

    t0 = _parse_iso(start) or (datetime(2010, 10, 1, tzinfo=timezone.utc))
    t1 = _parse_iso(end) or (t0 + timedelta(days=30))
    span_sec = max(int((t1 - t0).total_seconds()), 1)

    items: list[dict] = []
    for idx in range(cursor, min(cursor + limit, total)):
        rng = random.Random(seed * 100003 + idx)
        lo, hi = rng.choice(lon_spans)
        if lo > hi:
            lo, hi = hi, lo
        items.append({
            "user_id": f"u{rng.randint(1, 2000):04d}",
            "checkin_id": f"c{seed % 100000}-{idx:04d}",
            "checkin_time_utc": _to_utc_z(t0 + timedelta(seconds=rng.randint(0, span_sec))),
            "latitude": round(rng.uniform(min_lat, max_lat), 6),
            "longitude": round(rng.uniform(lo, hi), 6),
            "location_id": f"l{rng.randint(1, 800):03d}",
        })

    next_offset = cursor + len(items)
    has_more = next_offset < total
    return items, has_more, (str(next_offset) if has_more else None)


class MockHandler(BaseHTTPRequestHandler):
    server_version = "GowallaMock/1.0"
    protocol_version = "HTTP/1.1"

    # ---------- 响应封装 ----------
    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def _authed(self) -> bool:
        auth = self.headers.get("Authorization") or ""
        return auth.strip() == f"Bearer {MOCK_TOKEN}"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003 - 覆盖基类签名
        print(f"[mock] {self.address_string()} {fmt % args}", flush=True)

    # ---------- 路由 ----------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path, query = parsed.path.rstrip("/") or "/", parse_qs(parsed.query)

        if path == "/":
            self._send_json(200, {
                "service": "第二组 API Mock", "version": "1.0",
                "endpoints": ["POST /api/login", "GET /api/checkins"],
                "fail_mode": STATE["fail"],
            })
            return

        if path == "/api/openapi":
            self._send_json(200, {"title": "第二组 API (Mock)", "version": "1.0"})
            return

        if path == "/_mock/stats":
            self._send_json(200, {"count": len(CHECKINS_LOG), "requests": CHECKINS_LOG})
            return

        if path == "/api/checkins":
            self._handle_checkins(query)
            return

        self._send_json(404, {"detail": f"未实现的接口: GET {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"

        if path == "/api/login":
            data = self._read_json()
            if not data.get("username"):
                self._send_json(400, {"detail": "缺少 username"})
                return
            print(f"[mock] 登录成功 user={data.get('username')}", flush=True)
            self._send_json(200, {
                "access_token": MOCK_TOKEN,
                "token_type": "bearer",
                "expires_in": 3600,
                "role": "viewer",
            })
            return

        if path == "/_mock/state":
            data = self._read_json()
            if "fail" in data:
                STATE["fail"] = bool(data["fail"])
            if "reset_log" in data and data["reset_log"]:
                CHECKINS_LOG.clear()
            print(f"[mock] 状态更新 fail={STATE['fail']}", flush=True)
            self._send_json(200, {"fail": STATE["fail"], "count": len(CHECKINS_LOG)})
            return

        self._send_json(404, {"detail": f"未实现的接口: POST {path}"})

    # ---------- /api/checkins ----------
    def _handle_checkins(self, query: dict) -> None:
        if not self._authed():
            self._send_json(401, {"detail": "未认证或 Token 无效"})
            return

        bbox_raw = (query.get("bbox") or [""])[0]
        record = {
            "bbox": bbox_raw,
            "start": (query.get("start") or [None])[0],
            "end": (query.get("end") or [None])[0],
            "limit": (query.get("limit") or [None])[0],
            "cursor": (query.get("cursor") or [None])[0],
            "user_id": (query.get("user_id") or [None])[0],
            "location_id": (query.get("location_id") or [None])[0],
        }
        CHECKINS_LOG.append(record)
        print(f"[mock] /api/checkins bbox={bbox_raw} limit={record['limit']} "
              f"cursor={record['cursor']} 累计请求={len(CHECKINS_LOG)}", flush=True)

        if STATE["fail"]:
            self._send_json(500, {"detail": "Mock 故意返回 500（fail 模式），用于验证网关 502 容错"})
            return

        try:
            vals = [float(v) for v in bbox_raw.split(",")]
            if len(vals) != 4:
                raise ValueError
            bbox = (vals[0], vals[1], vals[2], vals[3])
        except ValueError:
            self._send_json(400, {"detail": "bbox 必须是 min_lon,min_lat,max_lon,max_lat 四个数字"})
            return
        if not (-180 <= bbox[0] <= 180 and -180 <= bbox[2] <= 180):
            self._send_json(400, {"detail": "经度必须在 [-180, 180]"})
            return
        if not (-90 <= bbox[1] <= 90 and -90 <= bbox[3] <= 90):
            self._send_json(400, {"detail": "纬度必须在 [-90, 90]"})
            return

        try:
            limit = max(1, min(int((query.get("limit") or ["500"])[0]), 2000))
        except ValueError:
            limit = 500
        try:
            cursor = max(0, int((query.get("cursor") or ["0"])[0]))
        except ValueError:
            cursor = 0

        seed_key = "|".join([
            bbox_raw, record["start"] or "", record["end"] or "",
            record["user_id"] or "", record["location_id"] or "",
        ])
        items, has_more, next_cursor = _build_items(
            bbox, record["start"], record["end"], limit, cursor, seed_key,
        )
        self._send_json(200, {"items": items, "has_more": has_more, "next_cursor": next_cursor,
                              "returned": len(items)})


def main() -> None:
    ap = argparse.ArgumentParser(description="第二组 API 本地 Mock")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--fail", action="store_true", help="启动即开启 fail 模式（验证网关 502）")
    args = ap.parse_args()

    STATE["fail"] = args.fail
    srv = ThreadingHTTPServer((args.host, args.port), MockHandler)
    print(f"[mock] 第二组 API Mock 已启动 http://{args.host}:{args.port}  fail={STATE['fail']}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[mock] 已停止", flush=True)
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
