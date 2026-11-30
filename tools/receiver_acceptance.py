"""Receiver API acceptance. Run inside the API container; standard library only."""
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

BASE = "http://127.0.0.1:8000"
RUN = uuid.uuid4().hex
UID = 900000000000000000 + int(RUN[:10], 16)
REPORT = {"run_id": RUN, "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
          "checks": [], "test_users": [str(UID), str(UID + 1), str(UID + 2)],
          "tasks": [], "cleanup": "not_started", "ok": False}
TOKENS = {}
CREATED = set()


def request(method, path, body=None, role="admin", expected=200, headers=None, raw=None):
    hdr = dict(headers or {})
    if role in TOKENS:
        hdr["Authorization"] = "Bearer " + TOKENS[role]
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
        hdr["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=raw, headers=hdr, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            code, content = response.status, response.read()
    except urllib.error.HTTPError as error:
        code, content = error.code, error.read()
    if code != expected:
        # Do not print request bodies, credentials, tokens or arbitrary server errors.
        raise AssertionError(f"{method} {path}: expected HTTP {expected}, got {code}")
    try:
        return json.loads(content)
    except (ValueError, UnicodeDecodeError):
        return content


def check(name, condition=True, detail=None):
    if not condition:
        raise AssertionError(name)
    REPORT["checks"].append({"name": name, "status": "passed", "detail": detail})


def query(uid, **params):
    return request("GET", "/api/checkins?" + urllib.parse.urlencode({"user_id": uid, **params}))


def wait_task(ident, state):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        result = request("GET", "/api/import-tasks/" + ident)
        if result["state"] == state:
            return result
        if result["state"] in ("clean_failed", "load_failed", "cancelled"):
            raise AssertionError("import task state: " + result["state"])
        time.sleep(1)
    raise AssertionError("import task timed out waiting for " + state)


def upload_sample(sample):
    boundary = "receiver-" + RUN
    content = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"receiver-{RUN}.tsv\"\r\n"
               "Content-Type: text/tab-separated-values\r\n\r\n").encode()
    content += sample.encode("utf-8") + f"\r\n--{boundary}--\r\n".encode()
    task = request("POST", "/api/import-tasks?drop_zero_zero=false", expected=201,
                   headers={"Content-Type": "multipart/form-data; boundary=" + boundary}, raw=content)
    REPORT["tasks"].append(task["task_id"])
    return task["task_id"]


def run():
    check("home_page", isinstance(request("GET", "/", role=None), bytes))
    check("api_docs", isinstance(request("GET", "/docs", role=None), bytes))
    schema = request("GET", "/openapi.json", role=None)
    required = ["/api/login", "/api/checkins", "/api/import-tasks"]
    check("api_contract", all(path in schema.get("paths", {}) for path in required))
    request("GET", "/api/checkins", role=None, expected=401)
    check("unauthenticated_query_rejected")
    request("POST", "/api/login", {"username": "admin", "password": uuid.uuid4().hex}, role=None, expected=401)
    check("incorrect_password_rejected")
    for role in ("admin", "viewer"):
        response = request("POST", "/api/login", {"username": role, "password": os.environ["API_" + role.upper() + "_PASSWORD"]}, role=None)
        TOKENS[role] = response["access_token"]
        check(role + "_login", response.get("role") == role)
    for uid in REPORT["test_users"]:
        check("test_user_is_unused_" + uid, query(uid, include_deleted="true")["items"] == [])

    body = {"user_id": str(UID), "location_id": str(UID), "checkin_time_utc": "2010-01-01T01:02:03Z",
            "latitude": "30.1234567890123", "longitude": "120.12", "content": "receiver-" + RUN}
    key = {"Idempotency-Key": RUN}
    request("POST", "/api/checkins", body, role="viewer", headers=key, expected=403)
    request("GET", "/api/import-tasks", role="viewer", expected=403)
    request("GET", "/api/checkins?include_deleted=true", role="viewer", expected=403)
    check("viewer_write_and_admin_access_rejected")
    original = request("POST", "/api/checkins", body, headers=key, expected=201)
    CREATED.add((str(UID), original["checkin_id"]))
    check("manual_create", original["user_id"] == str(UID) and original["version"] == 1)
    path = f"/api/users/{UID}/checkins/{original['checkin_id']}"
    same = request("POST", "/api/checkins", body, headers=key, expected=201)
    check("idempotent_request", same == original)
    request("POST", "/api/checkins", {**body, "content": "different"}, headers=key, expected=409)
    check("idempotency_key_payload_conflict")
    request("POST", "/api/checkins", body, headers={"Idempotency-Key": RUN + "-duplicate"}, expected=409)
    check("duplicate_checkin_rejected")
    rows = query(UID)["items"]
    check("user_query", len(rows) == 1 and rows[0]["checkin_id"] == original["checkin_id"])
    rows = query(UID, location_id=UID)["items"]
    check("location_query", len(rows) == 1)
    rows = query(UID, start="2010-01-01T00:00:00Z", end="2010-01-02T00:00:00Z")["items"]
    check("time_query", len(rows) == 1)
    check("time_query_excludes_other_period", query(UID, start="2011-01-01T00:00:00Z", end="2011-01-02T00:00:00Z")["items"] == [])
    check("spatial_query", len(query(UID, bbox="120,30,121,31")["items"]) == 1)
    check("spatial_query_excludes_other_area", query(UID, bbox="0,0,1,1")["items"] == [])
    check("viewer_query", len(request("GET", f"/api/checkins?user_id={UID}", role="viewer")["items"]) == 1)
    response = request("GET", f"/api/locations/{UID}/users")
    check("location_users", any(row["user_id"] == str(UID) for row in response["items"]))
    response = request("GET", f"/api/users/{UID}/time-distribution")
    check("time_distribution", sum(row["count"] for row in response["items"]) == 1)
    changed = request("PATCH", path, {"expected_version": 1, "content": "receiver-updated-" + RUN})
    check("manual_update", changed["version"] == 2 and changed["content"] == "receiver-updated-" + RUN)
    request("PATCH", path, {"expected_version": 1, "content": "stale"}, expected=409)
    check("stale_version_rejected")
    request("PATCH", path, {"expected_version": 2, "user_id": UID + 1}, expected=422)
    check("user_id_change_rejected")
    deleted = request("DELETE", path + "?expected_version=2")
    check("logical_delete", deleted["version"] == 3 and deleted["deleted_at"] is not None and query(UID)["items"] == [])
    check("deleted_record_is_retained", len(query(UID, include_deleted="true")["items"]) == 1)
    restored = request("POST", path + "/restore", {"expected_version": 3})
    check("restore", restored["version"] == 4 and restored["deleted_at"] is None and len(query(UID)["items"]) == 1)

    a = f"{UID+1}\t2010-01-01T00:00:00Z\t1\t2\t{UID+1}"
    lines = [a, f"{UID+1}\t2010-01-01T01:00:00Z\t3\t4\t{UID+1}",
             f"{UID+2}\t2010-01-01T02:00:00Z\t0\t0\t{UID+1}",
             f"{UID+2}\t2010-01-01T03:00:00Z\t5\t6\t{UID+1}", a,
             f"{UID+2}\t2010-01-01T04:00:00Z\t91\t2\t{UID+1}"]
    sample = "\n".join(lines) + "\n"
    REPORT["sample_tsv"] = sample
    for attempt in range(2):
        ident = upload_sample(sample)
        cleaned = wait_task(ident, "ready")
        expected_counts = (6, 4, 2)
        actual = (cleaned["raw_rows"], cleaned["clean_rows"], cleaned["removed_rows"])
        check("sample_cleaning_" + str(attempt + 1), actual == expected_counts,
              {"raw": actual[0], "kept": actual[1], "removed": actual[2]})
        artifact = request("GET", f"/api/import-tasks/{ident}/artifacts/anomalies")
        check("sample_duplicate_and_invalid_detected_" + str(attempt + 1),
              isinstance(artifact, bytes) and b"duplicate" in artifact and b"91" in artifact)
        request("POST", f"/api/import-tasks/{ident}/load")
        done = wait_task(ident, "completed")
        expected = (4, 0) if attempt == 0 else (0, 4)
        check("sample_import_" + str(attempt + 1), done["counts_verified"] and
              (done["inserted_rows"], done["duplicate_rows"]) == expected,
              {"inserted": done["inserted_rows"], "duplicates": done["duplicate_rows"]})
        for uid in (UID + 1, UID + 2):
            for row in query(uid)["items"]:
                if row["import_task_id"] == REPORT["tasks"][0]:
                    CREATED.add((str(uid), row["checkin_id"]))
        check("sample_stored_rows_" + str(attempt + 1),
              len(query(UID + 1)["items"]) + len(query(UID + 2)["items"]) == 4)


def cleanup():
    # Only purge records whose exact IDs were created in this run, or whose import
    # task is in this run. Preserve task history, audit history and runtime files.
    problems = []
    for uid in REPORT["test_users"]:
        if not TOKENS.get("admin"):
            continue
        try:
            rows = query(uid, include_deleted="true")["items"]
            for row in rows:
                owned = (uid, row["checkin_id"]) in CREATED or row["import_task_id"] in REPORT["tasks"]
                if not owned:
                    continue
                path = f"/api/users/{uid}/checkins/{row['checkin_id']}"
                if not row["deleted_at"]:
                    row = request("DELETE", path + "?expected_version=" + str(row["version"]))
                request("DELETE", path.replace("/api/", "/api/admin/", 1) + "/permanent?expected_version=" + str(row["version"]))
        except Exception as error:
            problems.append(type(error).__name__ + ": cleanup incomplete for test user " + uid)
    REPORT["cleanup"] = "failed" if problems else "passed"
    REPORT["cleanup_errors"] = problems


if __name__ == "__main__":
    try:
        run()
        REPORT["ok"] = True
    except Exception as error:
        REPORT["checks"].append({"name": "acceptance_interrupted", "status": "failed", "detail":
                                 str(error) if isinstance(error, AssertionError) else type(error).__name__})
    finally:
        cleanup()
        REPORT["ok"] = REPORT["ok"] and REPORT["cleanup"] == "passed"
        REPORT["remaining_tests"] = "none" if REPORT["ok"] else "not executed after the first failure"
        print(json.dumps(REPORT, ensure_ascii=True, indent=2))
    sys.exit(0 if REPORT["ok"] else 1)
