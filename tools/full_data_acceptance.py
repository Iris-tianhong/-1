"""Full Gowalla receiver acceptance inside the existing API container (stdlib)."""
import datetime
import gzip
import hashlib
import http.client
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8000"
EXPECTED_RAW = 6442892
EXPECTED_CLEAN = 6442262
EXPECTED_REMOVED = 630
EXPECTED_SOURCE_HASH = "4e02ea12586a1bfb986b468d78672ab256bab5e25559aca2cc23e1ecb55df1ea"
EXPECTED_CLEAN_HASH = "e9bc1d18547da77031856205bb8b86006fa4e3ce72a86b94e384513a29182347"
ROOT = Path(__file__).resolve().parent
RESULT = {"started": datetime.datetime.now(datetime.timezone.utc).isoformat(),
          "ok": False, "checks": [], "tasks": [], "failure": None,
          "note": "Full-data import preserves imported records and does not purge any business data."}
TOKEN = None
TOKEN_TIME = 0


def save():
    temp = ROOT / "full-result.json.tmp"
    temp.write_text(json.dumps(RESULT, ensure_ascii=True, indent=2), encoding="utf-8")
    temp.replace(ROOT / "full-result.json")


def checked(name, value=True, detail=None):
    RESULT["checks"].append({"name": name, "status": "passed" if value else "failed", "detail": detail})
    save()
    if not value:
        raise AssertionError(name)
    print("PASS " + name, flush=True)


def login():
    global TOKEN, TOKEN_TIME
    body = json.dumps({"username": "admin", "password": os.environ["API_ADMIN_PASSWORD"]}).encode()
    req = urllib.request.Request(BASE + "/api/login", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as response:
        TOKEN = json.load(response)["access_token"]
    TOKEN_TIME = time.monotonic()


def request(method, path, body=None):
    if not TOKEN or time.monotonic() - TOKEN_TIME > 900:
        login()
    raw = None if body is None else json.dumps(body).encode()
    headers = {"Authorization": "Bearer " + TOKEN}
    if raw is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=raw, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise AssertionError(f"HTTP {error.code}: {method} {path}") from None


def source_file(path):
    with path.open("rb") as f:
        compressed = f.read(2) == b"\x1f\x8b"
    output = ROOT / "teacher-source.txt" if compressed else path
    digest = hashlib.sha256()
    size = 0
    if compressed:
        print("Decompressing the selected teacher file...", flush=True)
        with gzip.open(path, "rb") as src, output.open("xb") as dst:
            for chunk in iter(lambda: src.read(4 * 1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
                dst.write(chunk)
    else:
        with path.open("rb") as src:
            for chunk in iter(lambda: src.read(4 * 1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
    RESULT["source"] = {"compressed_input": compressed, "uncompressed_bytes": size,
                        "uncompressed_sha256": digest.hexdigest()}
    checked("teacher_source_fingerprint", digest.hexdigest() == EXPECTED_SOURCE_HASH)
    return output


def upload(path):
    login()
    boundary = "gowalla-receiver-full-" + ROOT.name
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"teacher-checkins.txt\"\r\n"
            "Content-Type: text/plain\r\n\r\n").encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=1200)
    try:
        conn.putrequest("POST", "/api/import-tasks?drop_zero_zero=false")
        conn.putheader("Authorization", "Bearer " + TOKEN)
        conn.putheader("Content-Type", "multipart/form-data; boundary=" + boundary)
        conn.putheader("Content-Length", str(len(head) + path.stat().st_size + len(tail)))
        conn.endheaders()
        conn.send(head)
        sent = 0
        checkpoint = 0
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                conn.send(chunk)
                sent += len(chunk)
                pct = sent * 100 // path.stat().st_size
                if pct >= checkpoint:
                    print(f"Upload {pct}%", flush=True)
                    checkpoint += 20
        conn.send(tail)
        response = conn.getresponse()
        if response.status != 201:
            raise AssertionError("upload HTTP " + str(response.status))
        ident = json.loads(response.read())["task_id"]
    finally:
        conn.close()
    RESULT["tasks"].append({"task_id": ident, "state": "clean_queued"})
    save()
    return ident


def import_once(source, attempt):
    ident = upload(source)
    entry = RESULT["tasks"][-1]
    deadline = time.monotonic() + 8 * 3600
    requested_load = False
    checked_cleaning = False
    while time.monotonic() < deadline:
        task = request("GET", "/api/import-tasks/" + ident)
        fields = ["state", "raw_rows", "clean_rows", "removed_rows", "inserted_rows", "duplicate_rows", "counts_verified"]
        entry.update({key: task.get(key) for key in fields})
        save()
        print(json.dumps({"attempt": attempt, **{key: task.get(key) for key in fields}}, ensure_ascii=True), flush=True)
        if task["state"] == "ready" and not requested_load:
            summary = task.get("summary") or {}
            checked(f"clean_counts_{attempt}", (task["raw_rows"], task["clean_rows"], task["removed_rows"]) ==
                    (EXPECTED_RAW, EXPECTED_CLEAN, EXPECTED_REMOVED),
                    {"raw": task["raw_rows"], "clean": task["clean_rows"], "removed": task["removed_rows"]})
            checked(f"clean_hash_{attempt}", summary.get("cleaned_sha256") == EXPECTED_CLEAN_HASH)
            checked(f"duplicate_and_invalid_counts_{attempt}", summary.get("file_duplicates") == 601 and
                    task["removed_rows"] - summary.get("file_duplicates", 0) == 29)
            entry["cleaning_summary"] = summary
            checked_cleaning = True
            request("POST", f"/api/import-tasks/{ident}/load")
            requested_load = True
        elif task["state"] == "completed":
            checked(f"receipt_counts_verified_{attempt}", task.get("counts_verified") is True)
            checked(f"import_rows_accounted_{attempt}", task["inserted_rows"] + task["duplicate_rows"] == EXPECTED_CLEAN)
            if attempt == 1 and RESULT["database_before"]["checkins"]["stored"] == 0:
                checked("empty_database_first_import", task["inserted_rows"] == EXPECTED_CLEAN and task["duplicate_rows"] == 0)
            if attempt == 2:
                checked("full_reimport_is_duplicate_only", task["inserted_rows"] == 0 and task["duplicate_rows"] == EXPECTED_CLEAN)
            checked(f"cleaning_was_checked_{attempt}", checked_cleaning)
            return task
        elif task["state"] in ("clean_failed", "load_failed", "cancelled"):
            raise AssertionError(f"task {ident}: {task['state']}; task and committed data were preserved")
        time.sleep(10)
    raise AssertionError("full import exceeded 8 hours; task and committed data were preserved")


def snapshot():
    status = request("GET", "/api/admin/database-status")
    rows = request("GET", "/api/checkins?limit=10")["items"]
    # Stable identifiers and record content are used locally for persistence comparison.
    canonical = json.dumps(rows, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return {"database": status, "sample_rows": len(rows),
            "sample_fingerprint": hashlib.sha256(canonical.encode()).hexdigest()}


def run(source):
    pending = request("GET", "/api/import-tasks")
    active = [task for task in pending if task["state"] in ("clean_queued", "cleaning", "load_queued", "loading")]
    checked("no_other_import_is_running", not active)
    source = source_file(source)
    RESULT["database_before"] = request("GET", "/api/admin/database-status")
    save()
    first = import_once(source, 1)
    RESULT["database_after_first"] = request("GET", "/api/admin/database-status")
    checked("first_import_database_delta", RESULT["database_after_first"]["checkins"]["stored"] -
            RESULT["database_before"]["checkins"]["stored"] == first["inserted_rows"])
    RESULT["snapshot_before_reimport"] = snapshot()
    import_once(source, 2)
    RESULT["snapshot_after_reimport"] = snapshot()
    checked("reimport_keeps_total", RESULT["snapshot_before_reimport"]["database"]["checkins"] ==
            RESULT["snapshot_after_reimport"]["database"]["checkins"])
    checked("reimport_keeps_sample_records", RESULT["snapshot_before_reimport"]["sample_fingerprint"] ==
            RESULT["snapshot_after_reimport"]["sample_fingerprint"])
    RESULT["ok"] = True


if __name__ == "__main__":
    if sys.argv[1] == "snapshot":
        try:
            print(json.dumps(snapshot(), ensure_ascii=True))
        except Exception as error:
            print(json.dumps({"failed": type(error).__name__}))
            sys.exit(1)
        sys.exit(0)
    save()
    try:
        run(Path(sys.argv[2]))
    except Exception as error:
        RESULT["failure"] = str(error) if isinstance(error, AssertionError) else type(error).__name__
        RESULT["ok"] = False
        print("Stopped: " + RESULT["failure"], flush=True)
    finally:
        RESULT["finished"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        save()
    sys.exit(0 if RESULT["ok"] else 1)
