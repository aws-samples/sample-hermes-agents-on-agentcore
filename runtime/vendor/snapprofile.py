"""snapprofile: find what a Python agent on AgentCore Runtime V2 still loads after the snapshot restore, and how to fix it.

V2 resumes every new session from a snapshot taken after the agent initialised. Process memory, ramfs and tmpfs come
back intact (at ~0.7 s of startup per GB). The page cache does not, and image files are fetched on demand (~30 ms per
fetch when cold). Work done at import time is therefore paid once, when the snapshot is created; work deferred to the
first invocation is paid again by every new session.

In the agent, before any other import of the entry module:

    import snapprofile
    snapprofile.start()

    ...
    @app.entrypoint
    @snapprofile.invocation
    def invoke(payload): ...

The first SNAPPROFILE_INVOCATIONS (default 2) invocations of each VM are profiled: imports, files opened, disk reads,
page faults, the state at snapshot time (memory, threads, open connections) and what changed after the restore. A report
is logged as one "SNAPPROFILE {json}" line, followed by readable "SNAPPROFILE-ADVICE" lines. To aggregate across
sessions:

    python snapprofile.py collect --runtime-id my_agent-AbCdEf1234 --region eu-west-1 --since 2h
    python snapprofile.py analyze agent.log ...

`snapprofile.on_restore(fn)` registers fn to run once, at the start of the first invocation after a restore. Use it to
reseed random generators or reset connection pools that were created before the snapshot.
SNAPPROFILE=0 turns profiling off; on_restore still works.
"""

import ctypes
import functools
import hashlib
import inspect
import json
import os
import resource
import sys
import threading
import time

ENABLED = os.environ.get("SNAPPROFILE", "1") != "0"
PROFILE_INVOCATIONS = int(os.environ.get("SNAPPROFILE_INVOCATIONS", "2"))
TICK_S = 0.25
FREEZE_S = 2.0  # wall clock moving this much more than the monotonic clock between ticks means the VM was paused
IGNORED_PREFIXES = ("/proc/", "/sys/", "/dev/")
MEMORY_FS = {"tmpfs", "ramfs"}
STARTUP_BASE_S, STARTUP_S_PER_GB = 1.6, 0.7  # measured on V2 in eu-west-1, see FINDINGS.md
COLD_FETCH_MS, COLD_FETCH_BYTES = 30, 256 << 10

_lock = threading.Lock()
_local = threading.local()
_s = {
    "phase": "off",  # off | init | invocation | idle | done
    "t0_wall": None,
    "init_opens": set(),
    "snapshot_stats": None,
    "restore": None,
    "invocations": [],
    "active": 0,
    "current": None,
    "first": None,
    "on_restore": [],
    "restore_handled": False,
    "peak_cached_mb": 0,
}


# ---- low-level readers (Linux; empty results elsewhere) ----------------------------------------------------------------

def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def _kv_mb(path, keys):
    fields = dict(line.split(":", 1) for line in _read(path).splitlines() if ":" in line)
    return {k: int(fields[k].split()[0]) // 1024 for k in keys if k in fields}


def _meminfo():
    return _kv_mb("/proc/meminfo", ("MemTotal", "MemFree", "MemAvailable", "Cached", "Shmem"))


def _io():
    fields = dict(line.split(": ") for line in _read("/proc/self/io").splitlines() if ": " in line)
    return {k: int(fields.get(k, 0)) for k in ("rchar", "read_bytes")}


def _mounts():
    rows = [line.split()[1:3] for line in _read("/proc/self/mounts").splitlines() if len(line.split()) > 2]
    return sorted(rows, key=lambda r: len(r[0]), reverse=True)


def _fs_of(path, mounts):
    for mountpoint, fstype in mounts:
        if path == mountpoint or path.startswith(mountpoint.rstrip("/") + "/"):
            return fstype
    return None


def _tcp_established(inodes):
    """Remote host:port of outgoing TCP connections owned by this process (connections to its own listening ports,
    such as the request being served, are left out)."""
    rows = []
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        rows += [cols for cols in (line.split() for line in _read(name).splitlines()[1:]) if len(cols) > 9 and cols[9] in inodes]
    listening = {cols[1].split(":")[1] for cols in rows if cols[3] == "0A"}
    out = []
    for cols in rows:
        if cols[3] == "01" and cols[1].split(":")[1] not in listening:
            host, port = cols[2].split(":")
            raw = bytes.fromhex(host)
            if len(raw) == 4:
                addr = ".".join(str(b) for b in raw[::-1])
            else:
                words = [raw[i : i + 4][::-1] for i in range(0, 16, 4)]
                addr = ":".join(w.hex() for w in words)
            out.append(f"{addr}:{int(port, 16)}")
    return out


def _process_stats():
    rss = _kv_mb("/proc/self/status", ("VmRSS", "RssAnon", "RssFile", "RssShmem"))
    socket_inodes = set()
    try:
        for fd in os.listdir("/proc/self/fd"):
            target = os.readlink(f"/proc/self/fd/{fd}")
            if target.startswith("socket:["):
                socket_inodes.add(target[8:-1])
    except OSError:
        pass
    children = []
    for tid in (os.listdir("/proc/self/task") if os.path.isdir("/proc/self/task") else []):
        for pid in _read(f"/proc/self/task/{tid}/children").split():
            children.append(_read(f"/proc/{pid}/cmdline").replace("\0", " ").strip()[:120])
    memory_fs = {}
    for mountpoint, fstype in _mounts():
        if fstype not in MEMORY_FS or mountpoint.startswith(("/dev/", "/sys", "/run", "/proc")) and mountpoint != "/dev/shm":
            continue
        try:
            if fstype == "ramfs":  # statvfs reports no usage for ramfs: add up the files
                used = sum(os.path.getsize(os.path.join(root, f)) for root, _, names in os.walk(mountpoint) for f in names)
            else:
                st = os.statvfs(mountpoint)
                used = (st.f_blocks - st.f_bfree) * st.f_frsize
        except OSError:
            continue
        if used >> 20:
            memory_fs[mountpoint] = used >> 20
    return {
        "wall": time.time(),
        "rss_mb": rss,
        "meminfo": _meminfo(),
        "threads": sorted(t.name for t in threading.enumerate() if t.name != "snapprofile" and t is not threading.current_thread()),
        "tcp": _tcp_established(socket_inodes),
        "sockets": len(socket_inodes),
        "children": children,
        "memory_fs_mb": memory_fs,
    }


_libc = None


def _mapped_residency():
    """Resident fraction of file-backed mappings (shared libraries, mmapped data), as seen by mincore."""
    global _libc
    if not os.path.exists("/proc/self/maps"):
        return None
    if _libc is None:
        _libc = ctypes.CDLL(None, use_errno=True)
        _libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    page = os.sysconf("SC_PAGE_SIZE")
    files = {}
    for line in _read("/proc/self/maps").splitlines():
        cols = line.split(maxsplit=5)
        if len(cols) < 6 or not cols[5].startswith("/") or cols[5].endswith("(deleted)") or cols[5].startswith(IGNORED_PREFIXES):
            continue
        start, end = (int(x, 16) for x in cols[0].split("-"))
        vec = (ctypes.c_ubyte * ((end - start) // page))()
        if _libc.mincore(ctypes.c_void_p(start), end - start, vec) != 0:
            continue
        entry = files.setdefault(cols[5], [0, 0])
        entry[0] += sum(b & 1 for b in vec)
        entry[1] += len(vec)
    reliable = os.geteuid() == 0  # for files the caller can't write, mincore reports every page as resident
    total = sum(t for _, t in files.values())
    resident = sum(r for r, _ in files.values())
    worst = sorted(((p, r, t) for p, (r, t) in files.items()), key=lambda x: x[1] - x[2])[:10]
    return {
        "reliable": reliable,
        "files": len(files),
        "mapped_mb": round(total * page / 2**20, 1),
        "resident_pct": round(100 * resident / total, 1) if total else None,
        "least_resident": [{"path": p, "mapped_kb": t * page >> 10, "resident_pct": round(100 * r / t, 1)} for p, r, t in worst if t],
    }


def _fingerprints():
    def digest(value):
        return hashlib.sha256(repr(value).encode()).hexdigest()[:16]

    out = {"urandom": digest(os.urandom(16))}
    if "random" in sys.modules:
        out["random"] = digest(sys.modules["random"].getstate())
    if "numpy" in sys.modules:
        try:
            out["numpy"] = digest(sys.modules["numpy"].random.get_state()[1].tobytes())
        except Exception:
            pass
    return out


# ---- hooks -----------------------------------------------------------------------------------------------------------

def _audit(event, args):
    if event != "open":
        return
    phase = _s["phase"]
    if phase not in ("init", "invocation"):
        return
    path, mode, flags = (list(args) + [None, None])[:3]
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    if not isinstance(path, str):
        return
    if isinstance(mode, str) and any(c in mode for c in "wax+"):
        return
    if mode is None and isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR):
        return
    path = os.path.abspath(path)
    if path.startswith(IGNORED_PREFIXES):
        return
    if phase == "init":
        if len(_s["init_opens"]) < 100_000:
            _s["init_opens"].add(path)
    elif (current := _s["current"]) is not None:
        current["opens"][path] = current["opens"].get(path, 0) + 1


def _patch_imports():
    try:
        import _frozen_importlib as bootstrap
    except ImportError:
        import importlib._bootstrap as bootstrap
    original = bootstrap._find_and_load

    def _find_and_load(name, import_):
        current = _s["current"]
        if _s["phase"] != "invocation" or current is None:
            return original(name, import_)
        depth = getattr(_local, "depth", 0)
        _local.depth = depth + 1
        start = time.perf_counter()
        try:
            return original(name, import_)
        finally:
            _local.depth = depth
            ms = (time.perf_counter() - start) * 1e3
            module = sys.modules.get(name)
            spec = getattr(module, "__spec__", None)
            origin = getattr(spec, "origin", None)
            cached = getattr(spec, "cached", None)
            compiled = False
            if origin and origin.endswith(".py") and cached:
                try:
                    compiled = os.stat(cached).st_mtime >= _s["t0_wall"] - 1
                except OSError:
                    compiled = True  # no .pyc and none could be written: compiled from source
            current["imports"].append({"name": name, "ms": round(ms, 2), "depth": depth, "file": origin, "compiled": compiled})

    bootstrap._find_and_load = _find_and_load


def _watch():
    last = time.time() - time.monotonic()
    ticks = 0
    while _s["phase"] != "done" and not (_s["phase"] == "off" and _s["restore"]):
        time.sleep(TICK_S)
        offset = time.time() - time.monotonic()
        if offset - last > FREEZE_S and _s["restore"] is None:
            _s["restore"] = {
                "frozen_s": round(offset - last, 1),
                "at_wall": time.time(),
                "meminfo": _meminfo(),
                "io": _io(),
            }
        last = offset
        ticks += 1
        if _s["phase"] == "init" and ticks % 4 == 0:
            _s["snapshot_stats"] = _process_stats()
            # The platform drops the page cache shortly before the snapshot, so the last sample can miss it.
            _s["peak_cached_mb"] = max(_s["peak_cached_mb"], _s["snapshot_stats"]["meminfo"].get("Cached", 0))


def start():
    """Install the hooks. Call it first thing in the entry module, so the imports that follow count as init.
    With SNAPPROFILE=0 only the restore detection behind on_restore() runs."""
    if _s["t0_wall"] is not None:
        return
    _s["t0_wall"] = time.time()
    if ENABLED:
        _s["phase"] = "init"
        sys.addaudithook(_audit)
        _patch_imports()
    threading.Thread(target=_watch, name="snapprofile", daemon=True).start()


def restored_at():
    """Wall-clock time at which this VM was resumed from a snapshot, or None."""
    return (_s["restore"] or {}).get("at_wall")


def on_restore(fn):
    """Run fn() once, at the start of the first invocation after a snapshot restore (or V1 pause/resume)."""
    _s["on_restore"].append(fn)
    return fn


# ---- per invocation --------------------------------------------------------------------------------------------------

def _begin(args):
    start_wall, start_cpu = time.time(), time.process_time()
    with _lock:
        first = _s["first"] is None
        if first:
            _s["first"] = {"entry_wall": start_wall}
    if first:
        if _s["restore"] is not None and not _s["restore_handled"]:
            _s["restore_handled"] = True
            for fn in _s["on_restore"]:
                try:
                    fn()
                except Exception as e:  # never break the agent
                    print(f"SNAPPROFILE-ADVICE: on_restore callback {fn!r} failed: {e!r}", flush=True)
        if ENABLED:
            _s["first"] |= {
                "stats": _process_stats(),
                "mapped": _mapped_residency(),
                "fingerprints": _fingerprints(),
            }
    if not ENABLED or _s["phase"] == "done" or len(_s["invocations"]) + _s["active"] >= PROFILE_INVOCATIONS:
        return None
    session = next((getattr(a, "session_id", None) for a in args if getattr(a, "session_id", None)), None)
    record = {
        "n": len(_s["invocations"]) + _s["active"] + 1,
        "session_id": session,
        "start_wall": start_wall,
        "start_cpu": start_cpu,
        "io0": _io(),
        "ru0": resource.getrusage(resource.RUSAGE_SELF),
        "imports": [],
        "opens": {},
    }
    with _lock:
        _s["active"] += 1
        _s["current"] = record
        _s["phase"] = "invocation"
    return record


def _end(record):
    if record is None:
        return
    io1, ru1 = _io(), resource.getrusage(resource.RUSAGE_SELF)
    record |= {
        "wall_ms": round((time.time() - record.pop("start_wall")) * 1e3, 1),
        "cpu_ms": round((time.process_time() - record.pop("start_cpu")) * 1e3, 1),
        "disk_read_mb": round((io1["read_bytes"] - record["io0"]["read_bytes"]) / 2**20, 2),
        "majflt": ru1.ru_majflt - record["ru0"].ru_majflt,
    }
    del record["io0"], record["ru0"]
    with _lock:
        _s["active"] -= 1
        _s["invocations"].append(record)
        if _s["current"] is record:
            _s["current"] = None
        done = len(_s["invocations"]) >= PROFILE_INVOCATIONS
        _s["phase"] = "done" if done else ("invocation" if _s["active"] else "idle")
    if done:
        try:
            _emit(build_report())
        except Exception as e:  # never break the agent
            print(f"SNAPPROFILE-ADVICE: report failed: {e!r}", flush=True)


def invocation(fn):
    """Decorator for the agent's entrypoint (sync, async, generator or async generator)."""
    if inspect.isasyncgenfunction(fn):
        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            record = _begin(args)
            try:
                async for item in fn(*args, **kwargs):
                    yield item
            finally:
                _end(record)
    elif inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            record = _begin(args)
            try:
                return await fn(*args, **kwargs)
            finally:
                _end(record)
    elif inspect.isgeneratorfunction(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            record = _begin(args)
            try:
                yield from fn(*args, **kwargs)
            finally:
                _end(record)
    else:
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            record = _begin(args)
            try:
                return fn(*args, **kwargs)
            finally:
                _end(record)
    return wrapper


# ---- report and advice -----------------------------------------------------------------------------------------------

def _classify(path):
    p = path.replace("\\", "/")
    if "/botocore/data/" in p or "/boto3/data/" in p:
        return "sdk_models"
    if p.endswith((".pem", ".crt")) or "/certifi/" in p or "/etc/ssl/" in p:
        return "certificates"
    if p.endswith((".py", ".pyc")):
        return "python"
    if p.endswith((".so", ".dylib")) or ".so." in p:
        return "native"
    return "data"


def _cold_estimate_ms(size):
    return COLD_FETCH_MS * max(1, -(-size // COLD_FETCH_BYTES))


def _summarise_invocation(record, mounts):
    files = []
    for path, count in record["opens"].items():
        fstype = _fs_of(path, mounts)
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        files.append({
            "path": path,
            "kb": size >> 10,
            "count": count,
            "fs": fstype,
            "kind": _classify(path),
            "read_at_init": path in _s["init_opens"],
        })
    from_image = [f for f in files if f["fs"] not in MEMORY_FS]
    by_kind = {}
    for f in from_image:
        kind = by_kind.setdefault(f["kind"], {"files": 0, "kb": 0, "cold_estimate_ms": 0})
        kind["files"] += 1
        kind["kb"] += f["kb"]
        kind["cold_estimate_ms"] += _cold_estimate_ms(f["kb"] << 10)
    top_level = [i for i in record["imports"] if i["depth"] == 0]
    packages = {}
    for i in top_level:
        root = i["name"].split(".")[0]
        packages[root] = round(packages.get(root, 0) + i["ms"], 1)
    return {
        "n": record["n"],
        "session_id": record["session_id"],
        "wall_ms": record["wall_ms"],
        "cpu_ms": record["cpu_ms"],
        "disk_read_mb": record["disk_read_mb"],
        "majflt": record["majflt"],
        "imports": len(record["imports"]),
        "import_ms": round(sum(i["ms"] for i in top_level), 1),
        "import_packages_ms": dict(sorted(packages.items(), key=lambda kv: -kv[1])[:15]),
        "compiled_from_source": sum(1 for i in record["imports"] if i["compiled"]),
        "files_from_image": by_kind,
        "top_files": sorted(from_image, key=lambda f: -f["kb"])[:15],
        "rewarmed_files": [f["path"] for f in from_image if f["read_at_init"] and f["kind"] != "python"][:15],
    }


def _ca_bundle(mounts):
    """The CA bundle urllib3-based clients load for every new TLS connection, and the filesystem it is on."""
    if not any(m in sys.modules for m in ("urllib3", "botocore", "requests")):
        return None
    path = next((os.environ[k] for k in ("AWS_CA_BUNDLE", "REQUESTS_CA_BUNDLE") if os.environ.get(k)), None)
    if path is None and "botocore.httpsession" in sys.modules:
        path = sys.modules["botocore.httpsession"].get_cert_path(True)  # certifi's bundle if installed, else botocore's
    if path is None and "certifi" in sys.modules:
        path = sys.modules["certifi"].where()
    return {"path": path, "fs": _fs_of(os.path.realpath(path), mounts)} if path else None


def build_report():
    mounts = _mounts()
    first = _s["first"] or {}
    restore = _s["restore"]
    at_snapshot = _s["snapshot_stats"] if restore else first.get("stats")
    invocations = [_summarise_invocation(r, mounts) for r in sorted(_s["invocations"], key=lambda r: r["n"])]
    report = {
        "snapprofile": 1,
        "pid": os.getpid(),
        "restore": None if restore is None else {
            "frozen_s": restore["frozen_s"],
            "restore_to_first_invocation_ms": round((first.get("entry_wall", restore["at_wall"]) - restore["at_wall"]) * 1e3),
            "page_cache_mb_before": _s["peak_cached_mb"] or (at_snapshot or {}).get("meminfo", {}).get("Cached"),
            "page_cache_mb_after": restore["meminfo"].get("Cached"),
        },
        "init_s": round(((at_snapshot or {}).get("wall", time.time())) - _s["t0_wall"], 1),
        "at_snapshot": at_snapshot,
        "mapped_files": first.get("mapped"),
        "ca_bundle": _ca_bundle(mounts),
        "fingerprints": first.get("fingerprints"),
        "invocations": invocations,
    }
    report["advice"] = advise(report)
    return report


def advise(report):
    """Turn a report into a list of {id, severity, title, detail, fix}; severity is high, medium or info."""
    out = []

    def add(id, severity, title, detail, fix):
        out.append({"id": id, "severity": severity, "title": title, "detail": detail, "fix": fix})

    invs = report["invocations"]
    first = invs[0] if invs else None
    second = invs[1] if len(invs) > 1 else None
    snap = report["at_snapshot"] or {}
    restore = report["restore"]

    if restore is None:
        add("no_restore", "info", "No snapshot restore detected",
            "This VM was not resumed from a snapshot (local run, or a V1 cold start), so restore-specific findings are"
            " missing. Import and file findings still show what a V2 session would pay after a restore.",
            "Run on a V2 runtime for the full picture.")
    else:
        add("restore", "info", f"Resumed from a snapshot after {restore['frozen_s']:.0f} s",
            f"The handler started {restore['restore_to_first_invocation_ms']} ms after the VM resumed. The monotonic clock"
            f" skipped the {restore['frozen_s']:.0f} s spent in the snapshot; the wall clock did not.",
            "Timers, TTL caches and token lifetimes based on time.monotonic() should be re-validated after a restore.")
        ca = report.get("ca_bundle")
        if ca and ca["fs"] not in MEMORY_FS:
            add("ca_bundle_on_image", "medium", "New TLS connections read the CA bundle from the image",
                f"urllib3 (under botocore and requests) loads {ca['path']} for every new connection. The page cache is"
                " dropped at the snapshot, so the first connection after the restore reads it from the image again. In"
                " eu-west-1 that was ~520 KB and made the first call ~435 ms instead of ~200 ms on a cold image. OpenSSL"
                " reads it, so it doesn't appear in the file findings.",
                "At init, before creating clients, copy the bundle to /dev/shm and point AWS_CA_BUNDLE (botocore) or"
                " REQUESTS_CA_BUNDLE at the copy. Open the first connection in a background thread while the handler"
                " does local work.")
        before, after = restore.get("page_cache_mb_before"), restore.get("page_cache_mb_after")
        if before and after is not None and before - after > 100:
            add("page_cache_dropped", "info", f"Page cache dropped at snapshot: {before} MB at peak during init -> {after} MB",
                "Files read during init are not cached after the restore; they are fetched from the image again. Pages of"
                " memory-mapped files in use (shared libraries) do survive.",
                "Keep data you need in memory (a variable, a ramfs or /dev/shm), not just in the page cache.")

    if first:
        if first["import_ms"] > 50 or first["imports"] > 20:
            heavy = {k: v for k, v in first["import_packages_ms"].items() if v >= 10} or first["import_packages_ms"]
            pkgs = ", ".join(f"{k} ({v:.0f} ms)" for k, v in list(heavy.items())[:6])
            names = ", ".join(list(heavy)[:6])
            add("lazy_imports", "high" if first["import_ms"] > 300 else "medium",
                f"{first['imports']} modules imported during the first invocation ({first['import_ms']:.0f} ms)",
                f"Every new session pays this, because the snapshot was taken before these imports. Top packages: {pkgs}."
                + (f" The second invocation imported {second['imports']}." if second else ""),
                f"Import them at module level (e.g. `import {names}`), or exercise the code path once at init.")
        if first["compiled_from_source"] >= 10:
            add("no_bytecode", "medium",
                f"{first['compiled_from_source']} modules were compiled from source during the invocation",
                "The image has no .pyc files for them, so the first import after a restore also pays the compile.",
                "Build with bytecode: `UV_COMPILE_BYTECODE=1` (uv), `pip install --compile`, or `python -m compileall` in the"
                " Dockerfile.")
        kinds = first["files_from_image"]
        if kinds.get("sdk_models"):
            k = kinds["sdk_models"]
            add("sdk_clients_late", "high" if k["kb"] > 500 else "medium",
                f"boto3/botocore read {k['files']} service-model files ({k['kb']} KB) during the invocation",
                "A boto3 session or client was created after the restore. Each one reads its service models from the"
                f" image (up to ~{k['cold_estimate_ms']} ms when the image is cold).",
                "Create boto3 clients (and SDK objects that wrap them, e.g. Strands BedrockModel) at module level and"
                " reuse them across invocations.")
        if kinds.get("certificates"):
            add("tls_late", "medium", "TLS certificates loaded during the invocation",
                "An HTTP client or SSL context was created after the restore and read the CA bundle from the image.",
                "Create HTTP clients and SSL contexts at init and reuse them.")
        data = [f for f in first["top_files"] if f["kind"] == "data" and f["kb"] >= 64]
        if data:
            total_kb = sum(f["kb"] for f in data)
            listed = ", ".join(f"{f['path']} ({f['kb']} KB)" for f in data[:5])
            add("data_files_late", "high" if total_kb > 10_240 else "medium",
                f"{len(data)} data files ({total_kb} KB) read from the image during the invocation",
                f"Image reads after a restore run at 6-150 MB/s with ~30 ms per fetch when the image is cold. {listed}.",
                "Load them into memory at init. To keep file semantics, copy them to /dev/shm (up to 64 MB) or to a ramfs"
                " mounted at init (`mount -t ramfs ramfs /mnt/ram`, as root); both survive the snapshot.")
        if first["rewarmed_files"]:
            add("warming_lost", "medium", f"{len(first['rewarmed_files'])} files read at init were read again from the image",
                "Reading files at init to warm the page cache has no effect: the cache is dropped before the snapshot. "
                + ", ".join(first["rewarmed_files"][:5]),
                "Keep the contents in memory instead of re-reading the file.")
        if second and first["disk_read_mb"] > 5 * max(second["disk_read_mb"], 1):
            add("disk_reads", "info", f"{first['disk_read_mb']} MB read from disk in the first invocation",
                f"vs {second['disk_read_mb']} MB in the second; page faults on mapped files: {first['majflt']} vs"
                f" {second['majflt']}. Reads by native code (OpenSSL's CA bundle, the DNS resolver's files) are not"
                " attributed to files.", "See the import and file findings for where the reads come from.")
        if second and first["wall_ms"] - second["wall_ms"] > 200:
            add("first_slower", "info",
                f"First invocation {first['wall_ms'] - second['wall_ms']:.0f} ms slower than the second",
                f"{first['wall_ms']:.0f} ms vs {second['wall_ms']:.0f} ms (CPU {first['cpu_ms']:.0f} vs"
                f" {second['cpu_ms']:.0f} ms). Assuming similar payloads, that is the after-restore penalty inside the"
                " handler.", "Move the work listed above into init.")

    mapped = report.get("mapped_files")
    if mapped and mapped.get("resident_pct") is not None and mapped["reliable"]:
        majflt = first["majflt"] if first else 0
        add("mapped_cold", "medium" if majflt > 1000 else "info",
            f"Mapped files {mapped['resident_pct']}% resident after the restore ({mapped['mapped_mb']} MB mapped)",
            "Pages of shared libraries and mmapped files touched before the snapshot are kept; the rest are faulted in"
            f" from the image on first use ({majflt} major faults in the first invocation).",
            "Exercise the code paths at init so their pages are in the snapshot; read mmapped data you need into memory.")

    rss = snap.get("rss_mb", {})
    memory_mb = rss.get("RssAnon", rss.get("VmRSS", 0)) + rss.get("RssShmem", 0) + sum(
        v for k, v in snap.get("memory_fs_mb", {}).items() if k != "/dev/shm")
    if memory_mb:
        estimate = STARTUP_BASE_S + STARTUP_S_PER_GB * memory_mb / 1024
        add("footprint", "medium" if memory_mb > 1024 else "info",
            f"~{memory_mb} MB of memory in the snapshot (estimated startup ~{estimate:.1f} s)",
            f"Process memory {rss}, memory filesystems {snap.get('memory_fs_mb', {})}. V2 startup grows by ~0.7 s per GB.",
            "Keep what the first invocation needs; free large temporary objects at the end of init (`del x; gc.collect()`).")
    remote = [t for t in snap.get("tcp", []) if not t.startswith("169.254.")]
    if remote:
        add("stale_connections", "info", f"{len(remote)} outgoing connections were open at snapshot time",
            f"To {', '.join(sorted(set(remote))[:6])}. Every session inherits them, long after the peer closed them."
            " boto3 (urllib3) notices and reconnects without a retry; clients that don't check pooled connections"
            " before use will fail the first request.",
            "If init makes warm-up calls with such a client, close its pool at the end of init (boto3: `client.close()`,"
            " the client stays usable) or reset it in `snapprofile.on_restore`.")
    if any(t.startswith("169.254.") for t in snap.get("tcp", [])):
        add("credentials_at_init", "info", "Credentials were fetched before the snapshot",
            "A connection to the credentials endpoint (169.254.169.254) was open at snapshot time: every session starts"
            " with the same credentials, possibly fetched long ago.",
            "botocore refreshes them by wall-clock expiry, which is correct after a restore; check any credential cache"
            " of your own.")
    framework = ("MainThread", "AnyIO worker thread")
    threads = [t for t in snap.get("threads", []) if t not in framework]
    if threads:
        add("threads", "info", f"{len(threads)} threads were running at snapshot time", ", ".join(threads[:10]) + ".",
            "Background loops (heartbeats, token refreshers) resume with a clock that skipped the frozen time; make them"
            " tolerate that.")
    if snap.get("children"):
        add("children", "info", f"{len(snap['children'])} child processes survive the snapshot",
            "; ".join(snap["children"][:5]) + ". Their memory is restored too, so long-running helpers started at init"
            " (language servers, daemons) are warm in every session.", "Prefer this to starting them per invocation.")
    fp = report.get("fingerprints") or {}
    reseeded = "random" in sys.modules and sys.modules["random"].seed in _s["on_restore"]
    if "random" in fp and not reseeded:
        add("random_state", "medium", "The `random` module state is part of the snapshot",
            "Every session restored from this snapshot starts with the same random state, so random.random(), shuffle"
            " and choice return the same sequence in every session. `collect` shows whether fingerprints repeat.",
            "Reseed after the restore: `snapprofile.on_restore(random.seed)` (and numpy's generator if used). Use"
            " `secrets` or `os.urandom` for anything security-related.")
    return out


def _emit(report):
    print("SNAPPROFILE " + json.dumps(report, default=str), flush=True)
    for a in report["advice"]:
        print(f"SNAPPROFILE-ADVICE: [{a['severity']}] {a['title']}. {a['detail']} Fix: {a['fix']}", flush=True)


# ---- CLI: aggregate reports across sessions --------------------------------------------------------------------------

def _parse(lines):
    for line in lines:
        i = line.find("SNAPPROFILE {")
        if i >= 0:
            try:
                yield json.loads(line[i + len("SNAPPROFILE "):])
            except ValueError:
                pass


def _median(values):
    values = sorted(v for v in values if v is not None)
    return values[len(values) // 2] if values else None


def summarise(reports):
    if not reports:
        print("no SNAPPROFILE reports found")
        return
    restored = [r for r in reports if r.get("restore")]
    firsts = [r["invocations"][0] for r in reports if r.get("invocations")]
    seconds = [r["invocations"][1] for r in reports if len(r.get("invocations", [])) > 1]
    print(f"{len(reports)} VMs profiled, {len(restored)} resumed from a snapshot"
          + (f" (frozen median {_median([r['restore']['frozen_s'] for r in restored]):.0f} s,"
             f" restore -> handler median {_median([r['restore']['restore_to_first_invocation_ms'] for r in restored])} ms)"
             if restored else ""))
    rows = [("wall ms", "wall_ms"), ("cpu ms", "cpu_ms"), ("import ms", "import_ms"), ("modules imported", "imports"),
            ("disk read MB", "disk_read_mb"), ("major faults", "majflt")]
    resident = _median([(r.get("mapped_files") or {}).get("resident_pct") for r in reports])
    if resident is not None:
        print(f"mapped files resident after restore: median {resident}%")
    print(f"\n{'median':<18}{'1st invocation':>16}{'2nd invocation':>16}")
    for label, key in rows:
        a, b = _median([f[key] for f in firsts]), _median([s[key] for s in seconds])
        print(f"{label:<18}{'-' if a is None else f'{a:,.1f}':>16}{'-' if b is None else f'{b:,.1f}':>16}")

    packages = {}
    for f in firsts:
        for name, ms in f["import_packages_ms"].items():
            packages.setdefault(name, []).append(ms)
    if packages:
        print("\nimported during the 1st invocation (sessions, median ms):")
        for name, values in sorted(packages.items(), key=lambda kv: -_median(kv[1]) * len(kv[1]))[:12]:
            print(f"  {name:<30}{len(values):>4}{_median(values):>10.0f}")

    for key in ("urandom", "random", "numpy"):
        values = [r["fingerprints"][key] for r in reports if (r.get("fingerprints") or {}).get(key)]
        if len(values) > 1:
            same = max(values.count(v) for v in set(values))
            verdict = "unique in every session" if same == 1 else f"IDENTICAL in {same} of {len(values)} sessions"
            print(f"\n{key} state at the first invocation: {verdict}")

    seen = {}
    for r in reports:
        for a in r.get("advice", []):
            seen.setdefault(a["id"], [a, 0])[1] += 1
    order = {"high": 0, "medium": 1, "info": 2}
    print("\nadvice (sessions that raised it):")
    for a, count in sorted(seen.values(), key=lambda x: (order.get(x[0]["severity"], 3), -x[1])):
        print(f"\n[{a['severity']}] {a['title']}  ({count}/{len(reports)})\n  {a['detail']}\n  Fix: {a['fix']}")


def _collect(args):
    import boto3  # CLI only

    group = args.log_group or f"/aws/bedrock-agentcore/runtimes/{args.runtime_id}-{args.endpoint}"
    hours = float(args.since.rstrip("h"))
    logs = boto3.client("logs", region_name=args.region)
    params = {"logGroupName": group, "filterPattern": '"SNAPPROFILE {"', "startTime": int((time.time() - hours * 3600) * 1000)}
    lines = []
    for page in logs.get_paginator("filter_log_events").paginate(**params):
        lines += [e["message"] for e in page["events"]]
    return list(_parse(lines))


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="read reports from the runtime's CloudWatch log group")
    c.add_argument("--runtime-id")
    c.add_argument("--log-group", help="defaults to /aws/bedrock-agentcore/runtimes/<runtime-id>-<endpoint>")
    c.add_argument("--endpoint", default="DEFAULT")
    c.add_argument("--region", default=os.environ.get("AWS_REGION"))
    c.add_argument("--since", default="24h", help="hours, e.g. 2h")
    a = sub.add_parser("analyze", help="read reports from log files")
    a.add_argument("files", nargs="+")
    args = parser.parse_args()
    if args.cmd == "collect":
        if not (args.runtime_id or args.log_group):
            parser.error("--runtime-id or --log-group is required")
        reports = _collect(args)
    else:
        reports = []
        for name in args.files:
            with open(name) as f:
                reports += list(_parse(f))
    summarise(reports)


if __name__ == "__main__":
    main()
