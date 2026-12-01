#!/usr/bin/env python3
"""Shared auxiliary memory core, API v1 / schema v3.

This is a local, short-lived CLI. Host adapters must establish scope before
calling it. It is deliberately standard-library-only.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import shutil
import re
import secrets
import sqlite3
import sys
import time
import urllib.parse
import uuid
import codecs
from pathlib import Path

API_VERSION = 1
SCHEMA_VERSION = 3
MAX_REQUEST = 8 * 1024 * 1024
MAX_BODY = 1024 * 1024
MAX_OUTPUT = 32768
MAX_WARNINGS = 5
NORMAL_DEADLINE_SEC = 5.0
OPS = {"bootstrap", "search", "get", "save", "maintain"}
KINDS = {"profile", "preference", "fact", "decision", "policy", "reference"}
STATES = {"active", "archived"}
PROVENANCE = {"user_stated", "machine_verified", "unverified"}
BAM_V07_TRACKED = (
    "index.md", "canonical/policy.md", "canonical/profile.md", "canonical/facts.md",
    "state/current.md", "decisions/decisions.md", "candidates/pending.md",
    "references/archive.md", "runtime/HOT_STATE.md",
)
FIELDS = {"title", "body", "aliases", "tags"}
GUIDE = ("補助記憶は参照資料です。作業進捗の正本はDEV_STATEです。"
         "操作はbootstrap/search/get/save/maintainです。失敗時は返されたcodeに従い、"
         "scope不一致や破損を自動修復・別scopeへfallbackしません。")
_contract_path=Path(__file__).with_name("code-status-exit-contract.json")
_contract=json.loads(_contract_path.read_text(encoding="utf-8"))
if _contract.get("contract_version")!=2 or _contract.get("api_version")!=API_VERSION or type(_contract.get("codes")) is not dict:raise RuntimeError("invalid code/status/exit contract")
EXIT={name:item["exit"] for name,item in _contract["codes"].items() if item.get("layer")=="core"}
INCOMPLETE={name for name,item in _contract["codes"].items() if item.get("layer")=="core" and item.get("status")=="INCOMPLETE"}


class Fault(Exception):
    def __init__(self, code: str, hint: str = ""):
        super().__init__(code)
        self.code, self.hint = code, hint


def check_deadline(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise Fault("TIME_BUDGET_EXCEEDED")


def runtime_minimums_met():
    return tuple(sys.version_info[:2]) >= (3,11) and tuple(sqlite3.sqlite_version_info) >= (3,35,0)


def sqlite_error_code(exc):
    name=getattr(exc,"sqlite_errorname","")
    message=str(exc).lower()
    if isinstance(exc,sqlite3.OperationalError) and ("locked" in message or "busy" in message):return "STORE_BUSY"
    if name=="SQLITE_READONLY_ROLLBACK":return "RECOVERY_REQUIRED"
    if name.startswith("SQLITE_READONLY"):return "READ_ONLY_OPEN_FAILED"
    return "INTEGRITY_FAILED"


def pairs_no_duplicates(items):
    result = {}
    for k, v in items:
        if k in result:
            raise ValueError("duplicate JSON key")
        result[k] = v
    return result


def reject_constant(value):
    raise ValueError("non-JSON numeric constant")


def strict_json(raw: bytes):
    return json.loads(raw.decode("utf-8", "strict"), object_pairs_hook=pairs_no_duplicates,
                      parse_constant=reject_constant)


def canonical(value) -> bytes:
    def walk(v):
        if isinstance(v, str):
            if "\x00" in v or any(0xD800 <= ord(c) <= 0xDFFF for c in v):
                raise Fault("INVALID_RECORD", "NUL or surrogate is not allowed")
        elif isinstance(v, bool) or v is None or type(v) is int:
            return
        elif type(v) is float:
            if v != v or v in (float("inf"), float("-inf")):
                raise Fault("INVALID_RECORD", "non-finite number")
        elif isinstance(v, list):
            for x in v: walk(x)
        elif isinstance(v, dict):
            for k, x in v.items():
                if type(k) is not str: raise Fault("INVALID_RECORD", "object keys must be strings")
                walk(k); walk(x)
        else:
            raise Fault("INVALID_RECORD", "unsupported JSON type")
    walk(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8", "strict")


def digest(b: bytes) -> str: return hashlib.sha256(b).hexdigest()
def utcnow() -> str: return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
def is_int(v): return type(v) is int
def byte_len(s): return len(s.encode("utf-8", "strict"))


def utf8_prefix(value, limit):
    result=[];size=0
    for char in value:
        n=byte_len(char)
        if size+n>limit:break
        result.append(char);size+=n
    return "".join(result)


def json_bytes(v): return len(canonical(v))


def response_bytes(obj):
    obj = dict(obj); obj["response_bytes"] = 0
    for _ in range(10):
        raw = canonical(obj) + b"\n"
        if obj["response_bytes"] == len(raw): return raw
        obj["response_bytes"] = len(raw)
    fallback = {"api_version": 1, "op": None, "status": "ERROR", "code": "RESPONSE_ENCODING_ERROR",
                "store_id": None, "generation": None, "data": None, "warnings": [], "next": None,
                "response_bytes": 0}
    for _ in range(10):
        raw = canonical(fallback) + b"\n"
        if fallback["response_bytes"] == len(raw): return raw
        fallback["response_bytes"] = len(raw)
    raise RuntimeError("fixed response fallback failed")


def check_keys(obj, required, optional=()):
    if type(obj) is not dict or set(obj) - set(required) - set(optional) or set(required) - set(obj):
        raise Fault("INVALID_PARAMS", "unexpected or missing fields")


def text(v, name, max_bytes, allow_empty=True):
    if type(v) is not str or (not allow_empty and not v): raise Fault("INVALID_RECORD", name)
    try: n = byte_len(v)
    except UnicodeError: raise Fault("INVALID_RECORD", name)
    if n > max_bytes: raise Fault("INVALID_RECORD", name)
    if "\x00" in v or any(0xD800 <= ord(c) <= 0xDFFF for c in v): raise Fault("INVALID_RECORD", name)
    return v


def body_text(value):
    if type(value)is not str:raise Fault("INVALID_RECORD","body")
    try:size=byte_len(value)
    except UnicodeError:raise Fault("INVALID_RECORD","body")
    if size>MAX_BODY:raise Fault("RECORD_TOO_LARGE")
    return text(value,"body",MAX_BODY)


def utc_value(v):
    if v is None: return None
    if type(v) is not str: raise Fault("INVALID_RECORD", "observed_at")
    try:
        parsed = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
        if parsed.tzinfo is None: raise ValueError()
        return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError: raise Fault("INVALID_RECORD", "timezone required")


def validate_record(r, defaults=False):
    req = {"title", "kind", "body", "provenance"}
    opt = {"state", "required", "priority", "summary", "aliases", "tags", "sources", "observed_at"}
    check_keys(r, req, opt)
    x = {"title": text(r["title"], "title", 256, False), "kind": r["kind"],
         "state": r.get("state", "active"), "provenance": r["provenance"],
         "required": r.get("required", False), "priority": r.get("priority", 50),
         "summary": text(r.get("summary", ""), "summary", 512),
         "body": body_text(r["body"]), "observed_at": utc_value(r.get("observed_at")),
         "aliases": r.get("aliases", []), "tags": r.get("tags", []), "sources": r.get("sources", [])}
    if x["kind"] not in KINDS or x["state"] not in STATES or x["provenance"] not in PROVENANCE:
        raise Fault("INVALID_RECORD", "enum")
    if type(x["required"]) is not bool or not is_int(x["priority"]) or not 0 <= x["priority"] <= 100:
        raise Fault("INVALID_RECORD", "required/priority type or range")
    if x["required"] and (x["kind"] != "policy" or x["state"] != "active" or not x["body"].strip()):
        raise Fault("INVALID_RECORD", "required policy must be active and nonempty")
    for key, limit, maxlen in (("aliases",16,128),("tags",16,64)):
        a=x[key]
        if type(a) is not list or len(a)>limit or any(type(z) is not str for z in a): raise Fault("INVALID_RECORD",key)
        for z in a: text(z,key,maxlen,False)
        if len(set(a))!=len(a): raise Fault("INVALID_RECORD",key+" duplicates")
    src=x["sources"]
    if type(src) is not list or len(src)>8: raise Fault("INVALID_RECORD","sources")
    for item in src:
        check_keys(item,{"type","locator"},{"note"})
        if item["type"] not in {"file","url","observation","user_statement","legacy"}: raise Fault("INVALID_RECORD","source type")
        text(item["locator"],"locator",1024,False);text(item.get("note",""),"note",256)
        if item["type"]=="legacy" and not re.fullmatch(r"[0-9a-f]{32}",item["locator"]): raise Fault("INVALID_RECORD","legacy source id")
    if x["provenance"]=="machine_verified" and not src: raise Fault("INVALID_RECORD","machine_verified requires a source")
    if len(canonical({k:x[k] for k in x if k!="body"}))>4096: raise Fault("METADATA_TOO_LARGE")
    return x


def root_path(data_home, store_id):
    return contained_path(Path(data_home) / "stores" / store_id, data_home)


def is_reparse_path(path):
    try:
        mode=Path(path).lstat().st_mode
        if os.name=="nt":return bool(getattr(Path(path).lstat(),"st_file_attributes",0)&0x400)
        import stat
        return stat.S_ISLNK(mode)
    except OSError:return False


def is_within(path, root):
    try:return os.path.commonpath((os.path.normcase(str(path)),os.path.normcase(str(root))))==os.path.normcase(str(root))
    except (ValueError,OSError):return False


def ensure_local_root(path, sync_roots=()):
    """Compatibility name: use the selected location, without provider/path gates.

    sync_roots is an obsolete setting, not an allow/deny list. Actual read,
    write, lock and SQLite operations report their own results.
    """
    return Path(path).resolve()


def contained_path(path, root):
    """Resolve a generated/package member inside its explicitly selected root.

    Cloud attributes are irrelevant. An explicitly selected root may itself be
    a link; a member must still resolve within that root to avoid wrong writes.
    """
    try:
        resolved = Path(path).resolve()
        base = Path(root).resolve()
    except RuntimeError as exc:
        raise Fault("INTEGRITY_FAILED", "path resolution cycle") from exc
    if not is_within(resolved, base):
        raise Fault("INTEGRITY_FAILED", "member outside selected root")
    return resolved


def sync_root_report(path, config):
    # Retain the doctor field for older readers, without provider discovery.
    return {"state":"NOT_APPLICABLE", "selected_root":str(Path(path).resolve()),
            "path_class_restrictions":False, "cloud_sync_verified":False}


def config_path(home): return contained_path(Path(home) / "config.json", home)
def lock_path(home): return contained_path(Path(home) / "config.lock", home)


def acquire_lock(path, timeout=2.0):
    path.parent.mkdir(parents=True,exist_ok=True)
    path=contained_path(path,path.parent)
    f=open(path,"a+b"); deadline=time.monotonic()+timeout
    while True:
        try:
            if os.name=="nt":
                import msvcrt
                f.seek(0); msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            return f
        except (OSError,BlockingIOError):
            if time.monotonic()>=deadline: f.close();raise Fault("CONFIG_BUSY")
            time.sleep(.025)


def release_lock(f):
    if os.name=="nt":
        import msvcrt
        f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
    else:
        import fcntl
        fcntl.flock(f.fileno(),fcntl.LOCK_UN)
    f.close()


def config_read(home):
    p=config_path(home)
    if not p.exists(): raise Fault("NOT_INITIALIZED")
    try:
        c=strict_json(p.read_bytes())
        if type(c) is not dict or c.get("schema")!=1 or type(c.get("bindings")) is not list or ("sync_roots" in c and type(c["sync_roots"]) is not list): raise ValueError()
        return c
    except Exception: raise Fault("INTEGRITY_FAILED","config invalid")


def scope(req):
    c=req.get("context")
    if type(c) is not dict or set(c)-{"host","project_id","selection","session_id"}:raise Fault("SCOPE_MISMATCH")
    if c.get("selection")!="agent_asserted_host_verified" or c.get("host") not in ("codex","bionic"):raise Fault("SCOPE_MISMATCH")
    pid=text(c.get("project_id"),"project_id",256,False)
    return c["host"],pid


def binding_for(cfg,host,pid):
    matches=[b for b in cfg["bindings"] if b.get("host")==host and b.get("project_id")==pid]
    if len(matches)!=1:raise Fault("BINDING_MISSING" if not matches else "INTEGRITY_FAILED")
    b=matches[0]
    if set(b)!={"host","project_id","store_id","workspace_reference"} or not re.fullmatch(r"[0-9a-f]{32}",b["store_id"]):raise Fault("INTEGRITY_FAILED","binding")
    return b


def connect(db, readonly=False):
    p=Path(db)
    if not p.is_file(): raise Fault("NOT_INITIALIZED")
    if readonly:
        journal=Path(str(p)+"-journal")
        contained_path(journal,p.parent)
        if journal.exists():raise Fault("RECOVERY_REQUIRED")
        uri=p.resolve().as_uri()+"?mode=ro"
        c=sqlite3.connect(uri,uri=True,timeout=2,isolation_level=None)
        c.execute("PRAGMA query_only=ON")
    else:c=sqlite3.connect(p.resolve().as_uri()+"?mode=rw",uri=True,timeout=2,isolation_level=None)
    c.row_factory=sqlite3.Row;c.execute("PRAGMA foreign_keys=ON")
    if c.execute("PRAGMA foreign_keys").fetchone()[0]!=1:raise Fault("SCHEMA_UNSUPPORTED")
    if not readonly:
        c.execute("PRAGMA synchronous=FULL")
        if c.execute("PRAGMA synchronous").fetchone()[0]!=2:raise Fault("SCHEMA_UNSUPPORTED")
    if c.execute("PRAGMA journal_mode").fetchone()[0].lower()!="delete":raise Fault("SCHEMA_UNSUPPORTED")
    return c


def validate_schema(c,host,pid,store_id):
    meta=c.execute("SELECT * FROM store_meta WHERE singleton=1").fetchone()
    if not meta or meta["schema_version"]!=SCHEMA_VERSION or c.execute("PRAGMA user_version").fetchone()[0]!=SCHEMA_VERSION:raise Fault("SCHEMA_UNSUPPORTED")
    if meta["host_kind"]!=host or meta["project_id"]!=pid or meta["store_id"]!=store_id:raise Fault("SCOPE_MISMATCH")
    return meta


def generation_bump(c):c.execute("UPDATE store_meta SET generation=generation+1 WHERE singleton=1")


def content_hash(record):return digest(canonical(record))


def make_db(db,host,pid,store_id,initial_policies=(),deadline=None):
    check_deadline(deadline)
    schema=Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    c=sqlite3.connect(db,isolation_level=None);c.execute("PRAGMA journal_mode=DELETE");c.execute("PRAGMA synchronous=FULL");c.executescript(schema);c.execute("BEGIN IMMEDIATE")
    try:
        c.execute("INSERT INTO store_meta VALUES(1,3,?,?,?,?,0,0,?)",(store_id,uuid.uuid4().hex,host,pid,utcnow()))
        for r in initial_policies:
            check_deadline(deadline)
            if r.get("kind")!="policy" or r.get("state")!="active" or r.get("required") is not True:raise Fault("INVALID_RECORD")
            _create(c,validate_record(r))
        check_deadline(deadline);c.execute("COMMIT")
    except BaseException:c.execute("ROLLBACK");c.close();Path(db).unlink(missing_ok=True);raise
    c.close()


def atomic_config(home,cfg):
    p=config_path(home);tmp=p.with_name("config."+uuid.uuid4().hex+".tmp")
    raw=canonical(cfg)+b"\n"
    with open(tmp,"xb") as f:f.write(raw);f.flush();os.fsync(f.fileno())
    os.replace(tmp,p)


def initialize(home,host,pid,workspace,initial_policies=(),deadline=None):
    check_deadline(deadline)
    home=Path(home).resolve()
    cfg=config_read(home) if config_path(home).exists() else {"schema":1,"bindings":[]}
    ensure_local_root(home,cfg.get("sync_roots",[]))
    lock=acquire_lock(lock_path(home))
    try:
        check_deadline(deadline)
        cfg=config_read(home) if config_path(home).exists() else {"schema":1,"bindings":[]}
        ensure_local_root(home,cfg.get("sync_roots",[]));home.mkdir(parents=True,exist_ok=True)
        if any(b.get("host")==host and b.get("project_id")==pid for b in cfg["bindings"]):raise Fault("ALREADY_BOUND")
        check_deadline(deadline);sid=uuid.uuid4().hex;root=root_path(home,sid);root.mkdir(parents=True,exist_ok=False)
        try:make_db(root/"memory.sqlite",host,pid,sid,initial_policies,deadline)
        except BaseException:raise
        cfg["bindings"].append({"host":host,"project_id":pid,"store_id":sid,"workspace_reference":workspace})
        try:check_deadline(deadline)
        except Fault:
            shutil.rmtree(root)
            raise
        try:atomic_config(home,cfg)
        except BaseException:raise Fault("ORPHAN_STAGE","database created but binding failed")
        return sid
    finally:release_lock(lock)


def safe_source_file(root,rel):
    if type(rel)is not str or not rel or "\\" in rel or ":" in rel:raise Fault("INTEGRITY_FAILED","unsafe source path")
    rp=Path(rel)
    if rp.is_absolute() or ".." in rp.parts or "." in rp.parts:raise Fault("INTEGRITY_FAILED","unsafe source path")
    candidate=root/rp
    resolved=contained_path(candidate,root)
    if not is_within(resolved,root.resolve()) or not resolved.is_file():raise Fault("INTEGRITY_FAILED","source file missing or outside root")
    return resolved


def write_readable_export(c,target,deadline=None):
    rows=c.execute("SELECT entry_id,revision,title,kind,state,provenance,content_sha256,body FROM current_records ORDER BY entry_id")
    hasher=hashlib.sha256();size=0
    with open(target,"xb") as stream:
        def emit(line):
            nonlocal size
            raw=(line+"\n").encode("utf-8","strict");stream.write(raw);hasher.update(raw);size+=len(raw)
        for line in ("# Auxiliary memory export (readable view)","","This is a generated view. `snapshot.sqlite` and the JSONL files are the import sources.",""):emit(line)
        for row in rows:
            check_deadline(deadline)
            for line in (f"## {row['title']}","",f"- id: `{row['entry_id']}`","- revision: "+str(row["revision"]),"- kind: `"+row["kind"]+"`","- state: `"+row["state"]+"`","- provenance: `"+row["provenance"]+"`","- content_sha256: `"+row["content_sha256"]+"`","","### Body",""):emit(line)
            body_lines=row["body"].splitlines()
            for line in body_lines:emit("> "+line)
            if not body_lines:emit("> ")
            emit("")
        stream.flush();os.fsync(stream.fileno())
    return size,hasher.hexdigest()


def inventory_package(root,deadline=None):
    root=Path(root).resolve();found=set()
    def visit(directory, ancestors):
        check_deadline(deadline)
        resolved=contained_path(directory,root)
        if resolved in ancestors:raise Fault("INTEGRITY_FAILED","package directory cycle")
        with os.scandir(directory) as entries:
            for entry in entries:
                check_deadline(deadline)
                path=directory/entry.name;target=contained_path(path,root)
                if target.is_dir():
                    visit(path,ancestors|{resolved})
                elif target.is_file():
                    rel=path.relative_to(root).as_posix()
                    if rel in found:raise Fault("INTEGRITY_FAILED","duplicate export path")
                    found.add(rel)
                else:raise Fault("INTEGRITY_FAILED","package member unavailable")
    visit(root,set())
    return found


def hash_file(path,max_bytes=None,deadline=None):
    h=hashlib.sha256();size=0
    with open(path,"rb") as stream:
        while True:
            check_deadline(deadline)
            block=stream.read(65536)
            if not block:break
            size+=len(block)
            if max_bytes is not None and size>max_bytes:raise Fault("LEGACY_FILE_TOO_LARGE")
            h.update(block)
    return size,h.hexdigest()


def file_hash(path,deadline=None):return hash_file(path,64*1024*1024,deadline)


def declaration(value,raw_hash):
    if value is None:return "missing",None,None,"untracked"
    try:stored=canonical(value).decode("utf-8")
    except Fault:stored=json.dumps(str(value),ensure_ascii=False,separators=(",",":"))
    valid=type(value)is str and re.fullmatch(r"[0-9a-fA-F]{64}",value)
    if not valid:return "invalid",stored,None,"mismatch"
    return "valid",stored,value,"match" if value.lower()==raw_hash else "mismatch"


def semantic_paths(manifest,integrity):
    selected=set()
    for key in ("canonical_sources","default_read_order","optional_sources"):
        entries=manifest.get(key,[])
        if type(entries)is not list or any(type(x)is not str for x in entries):raise Fault("INTEGRITY_FAILED","invalid source manifest list")
        for entry in entries:
            norm=entry.rstrip("/")
            if entry.endswith("/"):
                selected.update(path for path in integrity if path.startswith(norm+"/"))
            else:selected.add(entry)
    return {x for x in selected if Path(x).suffix.lower() in {".md",".txt"} and not x.startswith(("tests/","runtime/"))}


def insert_legacy_file(c,source_id,source_kind,relative_path,path,declared_value,mtime,deadline=None):
    check_deadline(deadline);before=path.stat();size,raw_hash=file_hash(path,deadline);state,value_json,declared_hash,integrity=declaration(declared_value,raw_hash)
    c.execute("CREATE TABLE IF NOT EXISTS _migration_blob (rowid INTEGER PRIMARY KEY, raw_bytes BLOB NOT NULL)")
    cur=c.execute("INSERT INTO _migration_blob(raw_bytes) VALUES(zeroblob(?))",(size,))
    rowid=cur.lastrowid
    blob=c.blobopen("_migration_blob","raw_bytes",rowid,readonly=False);h=hashlib.sha256();written=0
    try:
        with open(path,"rb") as stream:
            while True:
                check_deadline(deadline)
                block=stream.read(65536)
                if not block:break
                blob.write(block);h.update(block);written+=len(block)
    finally:blob.close()
    after=path.stat()
    if written!=size or h.hexdigest()!=raw_hash or (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise Fault("SOURCE_CHANGED")
    c.execute("INSERT INTO legacy_sources SELECT ?,?,?,raw_bytes,?,?,?,?,?,?,? FROM _migration_blob WHERE rowid=?",(source_id,source_kind,relative_path,raw_hash,state,value_json,declared_hash,mtime,integrity,utcnow(),rowid))
    c.execute("DELETE FROM _migration_blob WHERE rowid=?",(rowid,))
    return raw_hash,size


def text_chunks(path,deadline=None):
    decoder=codecs.getincrementaldecoder("utf-8")("strict");buf=[];size=0;has_text=False
    with open(path,"rb") as stream:
        while True:
            check_deadline(deadline)
            raw=stream.read(65536)
            try:decoded=decoder.decode(raw,final=not raw)
            except UnicodeDecodeError:return
            if "\x00" in decoded:return
            for char in decoded:
                n=byte_len(char)
                if size+n>MAX_BODY:
                    yield "".join(buf);buf=[];size=0
                buf.append(char);size+=n;has_text=True
            if not raw:break
    if has_text or not buf:yield "".join(buf)


def create_migration_stage(home,host,pid,p,deadline=None):
    check_keys(p,{"action","phase","source_root","source_format"},{"deadline_sec"})
    source_format=p["source_format"]
    if p["phase"]!="stage" or source_format not in {"codex_v02","bam_v07"}:raise Fault("INVALID_PARAMS","supported migration formats are codex_v02 and bam_v07")
    unresolved=Path(p["source_root"])
    root=unresolved.resolve()
    if not root.is_dir():raise Fault("INVALID_PARAMS","source_root must be an existing directory")
    manifest_path=safe_source_file(root,"manifest.toml");manifest_raw=manifest_path.read_bytes()
    try:
        import tomllib
        manifest=tomllib.loads(manifest_raw.decode("utf-8","strict"))
    except Exception:raise Fault("INTEGRITY_FAILED",f"invalid {source_format} manifest")
    if source_format=="codex_v02":
        if type(manifest)is not dict or str(manifest.get("version"))!="0.2" or type(manifest.get("integrity"))is not dict:raise Fault("INTEGRITY_FAILED","unsupported codex_v02 manifest")
        integrity=manifest["integrity"]
        paths=set(integrity)|{"manifest.toml"}
        # Declared canonical paths are also required inputs even when the source
        # manifest omitted their hash; absence is preserved as an untracked source.
        for key in ("canonical_sources","default_read_order","optional_sources"):
            arr=manifest.get(key,[])
            if type(arr)is not list or any(type(x)is not str for x in arr):raise Fault("INTEGRITY_FAILED","invalid manifest path list")
            for rel in arr:
                if rel.endswith('/'):
                    # v0.2 manifests group tracked references with "references/".
                    # The directory is a selector; raw inputs remain the manifest's
                    # explicitly tracked files, not an attempt to open a directory.
                    norm=rel[:-1];rp=Path(norm)
                    if not norm or '\\' in norm or ':' in norm or rp.is_absolute() or '..' in rp.parts or '.' in rp.parts:raise Fault("INTEGRITY_FAILED","unsafe source directory")
                    directory=contained_path(root/rp,root)
                    if not directory.is_dir() or not is_within(directory.resolve(),root):raise Fault("INTEGRITY_FAILED","source directory missing or outside root")
                else:paths.add(rel)
    else:
        if type(manifest)is not dict or set(manifest)!={"bundle","integrity"} or type(manifest.get("bundle"))is not dict or type(manifest.get("integrity"))is not dict:
            raise Fault("INTEGRITY_FAILED","invalid bam_v07 manifest fields")
        bundle=manifest["bundle"]
        if set(bundle)!={"format_version","scope","created_at","updated_at"} or type(bundle.get("format_version"))is not int or bundle["format_version"]!=1:
            raise Fault("INTEGRITY_FAILED","unsupported bam_v07 bundle format")
        if bundle.get("scope")!="project":raise Fault("SCOPE_MISMATCH","bam_v07 chat scope cannot be imported into project memory")
        for key in ("created_at","updated_at"):
            value=bundle.get(key)
            if type(value)is not str or not value:raise Fault("INTEGRITY_FAILED","invalid bam_v07 bundle timestamp")
            try:
                parsed=dt.datetime.fromisoformat(value.replace("Z","+00:00"))
                if parsed.tzinfo is None:raise ValueError()
            except Exception:raise Fault("INTEGRITY_FAILED","invalid bam_v07 bundle timestamp")
        integrity=manifest["integrity"]
        if set(integrity)-set(BAM_V07_TRACKED):raise Fault("INTEGRITY_FAILED","unknown bam_v07 tracked path")
        paths=set(BAM_V07_TRACKED)|{"manifest.toml"}
    for rel in sorted(paths):check_deadline(deadline);safe_source_file(root,rel)
    checked={};stats={}
    for rel in sorted(paths):
        check_deadline(deadline);f=safe_source_file(root,rel);size,h=file_hash(f,deadline);decl=integrity.get(rel)
        state,value_json,decl_hash,integrity_state=declaration(decl,h)
        checked[rel]=(f,size,h,decl,integrity_state)
        st=f.stat();stats[rel]=(st.st_size,st.st_mtime_ns)
    home=Path(home).resolve();cfg=config_read(home);ensure_local_root(home,cfg.get("sync_roots",[]))
    sid=uuid.uuid4().hex;stage=root_path(home,sid);stage.mkdir(parents=True,exist_ok=False)
    dbpath=stage/"memory.sqlite";c=None
    try:
        make_db(dbpath,host,pid,sid)
        c=sqlite3.connect(dbpath,isolation_level=None);c.row_factory=sqlite3.Row;c.execute("PRAGMA foreign_keys=ON");c.execute("BEGIN IMMEDIATE")
        try:
            c.execute("UPDATE store_meta SET legacy_review_pending=1 WHERE singleton=1")
            source_ids={}
            for rel,(f,size,h,decl,_) in checked.items():
                check_deadline(deadline)
                source_id=uuid.uuid4().hex;source_ids[rel]=source_id;mtime=dt.datetime.fromtimestamp(f.stat().st_mtime,dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                insert_legacy_file(c,source_id,"codex_v02",rel,f,decl,mtime,deadline)
            if source_format=="codex_v02":semantic=semantic_paths(manifest,integrity)
            else:semantic=semantic_paths({"canonical_sources":list(BAM_V07_TRACKED)},integrity)
            semantic &= paths;imported_parts=0;raw_only=[]
            for rel in sorted(semantic):
                check_deadline(deadline)
                f=checked[rel][0]
                # A first pass prevents partial semantic import when the source
                # is binary, invalid UTF-8, or contains NUL.
                valid=True;decoder=codecs.getincrementaldecoder("utf-8")("strict")
                try:
                    with open(f,"rb") as stream:
                        while True:
                            check_deadline(deadline)
                            b=stream.read(65536);s=decoder.decode(b,final=not b)
                            if "\x00" in s:valid=False
                            if not b:break
                except UnicodeDecodeError:valid=False
                if not valid:raw_only.append(rel);continue
                for index,body in enumerate(text_chunks(f,deadline),1):
                    title=f"Legacy {source_ids[rel][:8]} part {index}"
                    record={"title":title,"kind":"reference","state":"archived","provenance":"unverified","required":False,"priority":50,"summary":rel,"body":body,"observed_at":None,"aliases":[],"tags":[],"sources":[{"type":"legacy","locator":source_ids[rel],"note":f"{rel} part {index}"}]}
                    _create(c,validate_record(record));imported_parts+=1
            for rel,(f,size,h,decl,_) in checked.items():
                check_deadline(deadline)
                after=f.stat()
                if (after.st_size,after.st_mtime_ns)!=stats[rel] or file_hash(f,deadline)!=(size,h):raise Fault("SOURCE_CHANGED")
            c.execute("DROP TABLE IF EXISTS _migration_blob");c.execute("UPDATE store_meta SET generation=1 WHERE singleton=1");check_deadline(deadline);c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:c.execute("ROLLBACK")
            raise
        meta=dbmeta(c);valid=validate_store(c,meta,deadline=deadline)
        if not valid["valid"]:raise Fault(valid["errors"][0])
        return "OK",{"stage_store_id":sid,"stage_root":str(stage),"source_format":source_format,"source_files":len(checked),"semantic_entries":imported_parts,"raw_only_paths":raw_only,"legacy_review_pending":True,"binding_changed":False},None,sid
    except BaseException:
        # Leave a visibly unbound stage for diagnosis; never alter the old root.
        raise
    finally:
        if c is not None:c.close()


def _snapshot(r):
    x=dict(r);x["created_at"]=utcnow();x["updated_at"]=x["created_at"]
    return x


def _create(c,r):
    eid=uuid.uuid4().hex;now=utcnow();r=dict(r);h=content_hash(r)
    c.execute("INSERT INTO entries VALUES(?,1,?)",(eid,now))
    _insert_version(c,eid,1,r,now,h)
    return eid


def _insert_version(c,eid,rev,r,now,h):
    for source in r["sources"]:
        if source["type"]=="legacy" and not c.execute("SELECT 1 FROM legacy_sources WHERE source_id=?",(source["locator"],)).fetchone():raise Fault("INVALID_RECORD","legacy source not found")
    c.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (eid,rev,r['title'],r['kind'],r['state'],r['provenance'],int(r['required']),r['priority'],r['summary'],r['body'],r['observed_at'],now,
               canonical(r['aliases']).decode('utf-8'),canonical(r['tags']).decode('utf-8'),canonical(r['sources']).decode('utf-8'),h))
    for typ,key in (("alias","aliases"),("tag","tags")):
        for val in r[key]:c.execute("INSERT INTO terms VALUES(?,?,?,?)",(eid,rev,typ,val))


def version_record(row):
    return {"title":row["title"],"kind":row["kind"],"state":row["state"],"provenance":row["provenance"],"required":bool(row["required"]),"priority":row["priority"],
            "summary":row["summary"],"body":row["body"],"observed_at":row["observed_at"],"aliases":json.loads(row["aliases_json"]),"tags":json.loads(row["tags_json"]),"sources":json.loads(row["sources_json"])}


def head_ok(c,eid):
    rows=c.execute("SELECT revision,updated_at FROM versions WHERE entry_id=? ORDER BY revision",(eid,)).fetchall()
    e=c.execute("SELECT current_revision,created_at FROM entries WHERE id=?",(eid,)).fetchone()
    return bool(rows and e and rows[0]["revision"]==1 and len(rows)==rows[-1]["revision"]==e["current_revision"] and e["created_at"]<=rows[0]["updated_at"] and all(a["updated_at"]<=b["updated_at"] for a,b in zip(rows,rows[1:])))


def receipt_hash(sid,op,params):
    p={k:v for k,v in params.items() if k not in ("request_id","budget_bytes")}
    if op=="save" and p.get("action")=="create" and isinstance(p.get("record"),dict):p["record"]=validate_record(p["record"])
    return digest(canonical({"api_version":1,"store_id":sid,"op":op,"params":p}))


def save(c,sid,p,deadline=None):
    check_keys(p,{"request_id","action"},{"record","id","expected_revision","set","body_patch","body_replace","expected_body_sha256","expected_content_sha256","budget_bytes"})
    rid=p["request_id"]
    if type(rid) is not str or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}",rid):raise Fault("INVALID_PARAMS")
    budget=p.get("budget_bytes",8192)
    if not is_int(budget) or not 2048<=budget<=32768:raise Fault("INVALID_PARAMS")
    ih=receipt_hash(sid,"save",p)
    c.execute("BEGIN IMMEDIATE")
    try:
        rec=c.execute("SELECT * FROM receipts WHERE request_id=?",(rid,)).fetchone()
        if rec:
            if rec["input_sha256"]!=ih:raise Fault("REQUEST_ID_REUSED")
            data=json.loads(rec["result_json"]);data["replayed"]=True
            probe={"api_version":1,"op":"save","status":"OK","code":"OK","store_id":sid,"generation":data.get("generation"),"data":data,"warnings":[],"next":None,"response_bytes":0}
            if len(response_bytes(probe))>budget:raise Fault("BUDGET_TOO_SMALL")
            check_deadline(deadline)
            c.execute("ROLLBACK")
            return "OK",data,False
        if p["action"]=="create":
            if set(p)-{"request_id","action","record","budget_bytes"} or "record" not in p:raise Fault("INVALID_PARAMS")
            eid=_create(c,validate_record(p["record"]));generation_bump(c);rev=1;code="OK"
        elif p["action"]=="update":
            eid=p.get("id");expected=p.get("expected_revision")
            if type(eid) is not str or not re.fullmatch("[0-9a-f]{32}",eid) or not is_int(expected) or expected<1:raise Fault("INVALID_PARAMS")
            entry=c.execute("SELECT * FROM entries WHERE id=?",(eid,)).fetchone()
            if not entry:raise Fault("NOT_FOUND")
            if not head_ok(c,eid):raise Fault("HEAD_INTEGRITY_FAILED")
            if entry["current_revision"]!=expected:raise Fault("REVISION_CONFLICT")
            row=c.execute("SELECT * FROM versions WHERE entry_id=? AND revision=?",(eid,expected)).fetchone();r=version_record(row)
            edits=p.get("set",{})
            if type(edits) is not dict or set(edits)-{"title","kind","state","provenance","required","priority","summary","aliases","tags","sources","observed_at"}:raise Fault("INVALID_PARAMS")
            r.update(edits)
            if "body_patch" in p:
                if "body_replace" in p:raise Fault("INVALID_PARAMS")
                patch=p["body_patch"];check_keys(patch,{"old","new"});old=body_text(patch["old"])
                if not old:raise Fault("INVALID_RECORD","empty patch old")
                new=body_text(patch["new"])
                if r["body"].count(old)!=1:raise Fault("PATCH_NOT_UNIQUE")
                r["body"]=r["body"].replace(old,new,1)
            elif "body_replace" in p:
                if p.get("expected_body_sha256")!=digest(r["body"].encode()):raise Fault("REVISION_CONFLICT")
                r["body"]=body_text(p["body_replace"])
            elif set(p)&{"expected_body_sha256","expected_content_sha256"}:raise Fault("INVALID_PARAMS")
            if p.get("expected_content_sha256") is not None and p["expected_content_sha256"]!=row["content_sha256"]:raise Fault("REVISION_CONFLICT")
            r=validate_record(r)
            if content_hash(r)==row["content_sha256"]:code="NO_CHANGE";rev=expected
            else:
                rev=expected+1;now=max(utcnow(),row["updated_at"]);_insert_version(c,eid,rev,r,now,content_hash(r))
                cur=c.execute("UPDATE entries SET current_revision=? WHERE id=? AND current_revision=?",(rev,eid,expected))
                if cur.rowcount!=1:raise Fault("REVISION_CONFLICT")
                generation_bump(c);code="OK"
        else:raise Fault("INVALID_PARAMS")
        data={"id":eid,"revision":rev,"generation":c.execute("SELECT generation FROM store_meta").fetchone()[0],"replayed":False}
        c.execute("INSERT INTO receipts VALUES(?,?,?,?,?)",(rid,"save",ih,json.dumps(data,separators=(",",":")),utcnow()))
        check_deadline(deadline);c.execute("COMMIT");return code,data,True
    except BaseException:
        if c.in_transaction:c.execute("ROLLBACK")
        raise


def normalize_terms(p):
    terms=p.get("terms")
    if terms is not None and (type(terms) is not list or not terms or any(type(x)is not str or not x for x in terms)):raise Fault("INVALID_QUERY")
    if terms is None:return None
    try:
        if len(terms)>8 or any(byte_len(x)>512 or "\x00" in x or any(0xD800<=ord(c)<=0xDFFF for c in x) for x in terms):raise Fault("INVALID_QUERY")
    except UnicodeError:raise Fault("INVALID_QUERY")
    return terms


def search(c,meta,p,budget):
    allowed={"terms","match","fields","combine","filters","view","limit","budget_bytes","cursor"}
    if set(p)-allowed:raise Fault("INVALID_PARAMS")
    if "cursor" in p and (type(p["cursor"]) is not str or not p["cursor"] or len(p["cursor"])>2048):raise Fault("INVALID_CURSOR")
    terms=normalize_terms(p);match=p.get("match","contains");fields=p.get("fields",sorted(FIELDS));combine=p.get("combine","all")
    if match not in ("exact","contains") or type(fields)is not list or not fields or any(type(f)is not str for f in fields) or set(fields)-FIELDS or combine not in ("all","any"):raise Fault("INVALID_QUERY")
    limit=p.get("limit",20)
    if not is_int(limit) or not 1<=limit<=100:raise Fault("INVALID_QUERY")
    filters=p.get("filters",{});allowedf={"kind","state","updated_from","updated_before","tags"}
    if type(filters)is not dict or set(filters)-allowedf:raise Fault("UNSUPPORTED_FILTER")
    view=p.get("view","current")
    if view not in ("current","history","all"):raise Fault("INVALID_QUERY")
    q="SELECT v.*,e.created_at,e.current_revision FROM versions v JOIN entries e ON e.id=v.entry_id WHERE 1=1";args=[]
    if view=="current":q+=" AND v.revision=e.current_revision"
    elif view=="history":q+=" AND v.revision<e.current_revision"
    if "state" not in filters:q+=" AND v.state='active'"
    for key,valid in (("kind",KINDS),("state",STATES)):
        if key in filters:
            vals=filters[key]
            if type(vals)is not list or not vals or any(type(v)is not str for v in vals) or set(vals)-valid:raise Fault("INVALID_QUERY")
            q+=" AND v."+key+" IN ("+','.join('?' for _ in vals)+")";args+=vals
    for key,op in (("updated_from",">="),("updated_before","<")):
        if key in filters:
            try:value=utc_value(filters[key])
            except Fault:raise Fault("INVALID_QUERY")
            q+=" AND v.updated_at"+op+"?";args.append(value)
    if "tags" in filters:
        vals=filters["tags"]
        if type(vals)is not list or not vals:raise Fault("INVALID_QUERY")
        for t in vals:q+=" AND EXISTS(SELECT 1 FROM terms t WHERE t.entry_id=v.entry_id AND t.revision=v.revision AND t.term_type='tag' AND t.value=?)";args.append(text(t,"tag",64,False))
    if terms is not None:
        clauses=[];termargs=[]
        for term in terms:
            fieldsql=[]
            for f in fields:
                if f=="title":
                    fieldsql.append(("instr(v.title,?)>0" if match=="contains" else "v.title=? COLLATE BINARY"));termargs.append(term)
                elif f=="body":
                    fieldsql.append(("instr(v.body,?)>0" if match=="contains" else "v.body=? COLLATE BINARY"));termargs.append(term)
                else:
                    typ="alias" if f=="aliases" else "tag";op="instr(t.value,?)>0" if match=="contains" else "t.value=? COLLATE BINARY"
                    fieldsql.append("EXISTS(SELECT 1 FROM terms t WHERE t.entry_id=v.entry_id AND t.revision=v.revision AND t.term_type='"+typ+"' AND "+op+")");termargs.append(term)
            clauses.append("("+" OR ".join(fieldsql)+")")
        q+=" AND ("+(" AND " if combine=="all" else " OR ").join(clauses)+")";args+=termargs
    cursor=p.get("cursor");last=None
    query={k:v for k,v in p.items() if k not in ("budget_bytes","limit","cursor")}
    qhash=digest(canonical(query))
    if len(canonical(query))>2048:raise Fault("QUERY_TOO_LARGE")
    if cursor:
        try:
            raw=base64.urlsafe_b64decode(cursor+"="*((4-len(cursor)%4)%4));cur=strict_json(raw)
            if cur["store_id"]!=meta["store_id"] or cur["incarnation"]!=meta["incarnation_id"] or cur["generation"]!=meta["generation"] or cur["query_sha256"]!=qhash or cur["op"]!="search":raise Fault("STALE_CURSOR")
            if cur.get("cursor_version")!=1 or type(cur.get("last_id"))is not str or not re.fullmatch(r"[0-9a-f]{32}",cur["last_id"]) or not is_int(cur.get("last_revision")) or cur["last_revision"]<1:raise Fault("INVALID_CURSOR")
            last=(cur["last_id"],cur["last_revision"])
        except Fault:raise
        except Exception:raise Fault("INVALID_CURSOR")
    if last:q+=" AND (v.entry_id>? OR (v.entry_id=? AND v.revision>?))";args += [last[0],last[0],last[1]]
    q+=" ORDER BY v.entry_id COLLATE BINARY,v.revision LIMIT ?";args.append(limit+1)
    rows=c.execute(q,args).fetchall();more=len(rows)>limit;rows=rows[:limit]
    items=[]
    for x in rows:
        rec=version_record(x);matched=[]
        matched_fields=set()
        if terms is not None:
            for term in terms:
                for f in fields:
                    vals=[rec["title"]] if f=="title" else [rec["body"]] if f=="body" else rec[f]
                    if any((term==val if match=="exact" else term in val) for val in vals):
                        if term not in matched:matched.append(term)
                        matched_fields.add(f)
        snippet=""
        if terms and rec["body"]:
            pos=rec["body"].find(terms[0]);snippet=utf8_prefix(rec["body"][max(0,pos-60):max(0,pos)+100] if pos>=0 else rec["body"],160)
        items.append({"id":x["entry_id"],"revision":x["revision"],"is_current":x["revision"]==x["current_revision"],"updated_at":x["updated_at"],"title":utf8_prefix(rec["title"],128),"kind":rec["kind"],"state":rec["state"],"summary":utf8_prefix(rec["summary"],160),"snippet":snippet,"matched_terms":matched,"matched_fields":sorted(matched_fields),"source":(rec["sources"][0] if rec["sources"] else None),"content_sha256":x["content_sha256"]})
    nextcur=None
    if more and rows:
        row=rows[-1];data={"cursor_version":1,"store_id":meta["store_id"],"incarnation":meta["incarnation_id"],"generation":meta["generation"],"op":"search","query_sha256":qhash,"last_id":row["entry_id"],"last_revision":row["revision"]}
        nextcur=base64.urlsafe_b64encode(canonical(data)).decode().rstrip("=")
    result={"items":items,"returned_count":len(items),"has_more":more,"applied_conditions":{"terms":terms,"match":match,"fields":fields,"combine":combine,"filters":filters,"view":view}}
    def fits():
        envelope={"api_version":1,"op":"search","status":"OK","code":"OK","store_id":meta["store_id"],"generation":meta["generation"],"data":result,"warnings":[],"next":nextcur,"response_bytes":0}
        return len(response_bytes(envelope))<=budget
    while result["items"] and not fits():
        result["items"].pop();result["returned_count"]-=1;more=True;result["has_more"]=True
    if not fits():raise Fault("BUDGET_TOO_SMALL")
    if more and not result["items"] and rows:raise Fault("BUDGET_TOO_SMALL")
    if more and result["items"]:
        row=rows[result["returned_count"]-1]
        nextcur=base64.urlsafe_b64encode(canonical({"cursor_version":1,"store_id":meta["store_id"],"incarnation":meta["incarnation_id"],"generation":meta["generation"],"op":"search","query_sha256":qhash,"last_id":row["entry_id"],"last_revision":row["revision"]})).decode().rstrip("=")
    return result,nextcur


def dbmeta(c):return c.execute("SELECT * FROM store_meta WHERE singleton=1").fetchone()


def get(c,meta,p,budget):
    if set(p)-{"part","id","revision","cursor","budget_bytes","limit","offset","source_id"}:raise Fault("INVALID_PARAMS")
    if "cursor" in p and (type(p["cursor"]) is not str or not p["cursor"] or len(p["cursor"])>2048):raise Fault("INVALID_CURSOR")
    part=p.get("part","body")
    if part=="required":
        if set(p)-{"part","cursor","limit","budget_bytes"}:raise Fault("INVALID_PARAMS")
        limit=p.get("limit",20);cur=p.get("cursor")
        return required_page(c,meta,limit,cur,budget)
    if part=="legacy":
        if set(p)-{"part","source_id","cursor","offset","budget_bytes"}:raise Fault("INVALID_PARAMS")
        return legacy_get(c,meta,p,budget)
    if part not in ("body","metadata","versions"):raise Fault("INVALID_PARAMS")
    if part=="versions" and set(p)-{"part","id","budget_bytes"}:raise Fault("INVALID_PARAMS")
    if part=="metadata" and set(p)-{"part","id","revision","budget_bytes"}:raise Fault("INVALID_PARAMS")
    if part=="body" and set(p)-{"part","id","revision","cursor","budget_bytes","offset"}:raise Fault("INVALID_PARAMS")
    eid=p.get("id");rev=p.get("revision");cursor=p.get("cursor")
    body_offset=0;cursor_hash=None
    if cursor:
        if "offset" in p or type(cursor)is not str or len(cursor)>2048:raise Fault("INVALID_CURSOR")
        try:
            cur=strict_json(base64.urlsafe_b64decode(cursor+"="*((4-len(cursor)%4)%4)))
            if cur.get("store_id")!=meta["store_id"] or cur.get("incarnation")!=meta["incarnation_id"]:raise Fault("STALE_CURSOR")
            if part!="body" or cur.get("part")!="body" or (eid is not None and eid!=cur.get("id")) or (rev is not None and rev!=cur.get("revision")) or type(cur.get("id")) is not str or not re.fullmatch(r"[0-9a-f]{32}",cur["id"]) or type(cur.get("content_sha256")) is not str or not re.fullmatch(r"[0-9a-f]{64}",cur["content_sha256"]):raise Fault("INVALID_CURSOR")
            if cur.get("cursor_version")!=1 or type(cur.get("revision")) is not int or type(cur.get("offset_codepoints")) is not int or cur["offset_codepoints"]<0:raise Fault("INVALID_CURSOR")
            eid=cur["id"];rev=cur["revision"];body_offset=cur["offset_codepoints"];cursor_hash=cur.get("content_sha256")
        except Fault:raise
        except Exception:raise Fault("INVALID_CURSOR")
    if type(eid)is not str or not re.fullmatch(r"[0-9a-f]{32}",eid):raise Fault("INVALID_PARAMS")
    nextcur=None
    if part=="versions":
        if rev is not None:raise Fault("INVALID_PARAMS")
        rows=c.execute("SELECT revision,updated_at,state,content_sha256 FROM versions WHERE entry_id=? ORDER BY revision",(eid,)).fetchall()
        if not rows:raise Fault("NOT_FOUND")
        return {"id":eid,"versions":[dict(x) for x in rows]},None
    e=c.execute("SELECT * FROM entries WHERE id=?",(eid,)).fetchone()
    if not e:raise Fault("NOT_FOUND")
    rev=e["current_revision"] if rev is None else rev
    if not is_int(rev) or rev<1:raise Fault("INVALID_PARAMS")
    r=c.execute("SELECT * FROM versions WHERE entry_id=? AND revision=?",(eid,rev)).fetchone()
    if not r:raise Fault("NOT_FOUND")
    if cursor_hash is not None and cursor_hash!=r["content_sha256"]:raise Fault("STALE_CURSOR")
    record=version_record(r)
    if part=="metadata":record.pop("body")
    elif part=="body":
        offset=body_offset if cursor else p.get("offset",0)
        if not is_int(offset) or offset<0 or offset>len(record["body"]):raise Fault("INVALID_CURSOR")
        body=record["body"];piece=body[offset:offset+max(1,min(2048,budget//8))];nxt=offset+len(piece)
        record={"id":eid,"revision":rev,"body":piece,"full_body_bytes":byte_len(body),"returned_body_bytes":byte_len(piece),"body_sha256":digest(body.encode()),"content_sha256":r["content_sha256"],"offset_codepoints":offset,"next_offset_codepoints":nxt if nxt<len(body) else None}
        nextcur=None
        if nxt<len(body):
            nextcur=base64.urlsafe_b64encode(canonical({"cursor_version":1,"part":"body","store_id":meta["store_id"],"incarnation":meta["incarnation_id"],"id":eid,"revision":rev,"content_sha256":r["content_sha256"],"offset_codepoints":nxt,"position_unit":"unicode_codepoint"})).decode().rstrip("=")
    else:raise Fault("INVALID_PARAMS")
    return {"id":eid,"revision":rev,"is_current":rev==e["current_revision"],"created_at":e["created_at"],"updated_at":r["updated_at"],"content_sha256":r["content_sha256"],"record":record},nextcur


def required_page(c,meta,limit,cursor,budget):
    if not is_int(limit) or not 1<=limit<=100:raise Fault("INVALID_PARAMS")
    if cursor is not None and (type(cursor)is not str or not cursor or len(cursor)>2048):raise Fault("INVALID_CURSOR")
    qhash=digest(b"required:v1");last=None
    if cursor:
        try:
            cur=strict_json(base64.urlsafe_b64decode(cursor+"="*((4-len(cursor)%4)%4)))
            if cur["store_id"]!=meta["store_id"] or cur["incarnation"]!=meta["incarnation_id"] or cur["generation"]!=meta["generation"] or cur["query_sha256"]!=qhash:raise Fault("STALE_CURSOR")
            if cur.get("cursor_version")!=1 or not is_int(cur.get("last_priority")) or type(cur.get("last_id")) is not str or not re.fullmatch(r"[0-9a-f]{32}",cur["last_id"]):raise Fault("INVALID_CURSOR")
            last=(cur["last_priority"],cur["last_id"])
        except Fault:raise
        except Exception:raise Fault("INVALID_CURSOR")
    base=" FROM versions v JOIN entries e ON e.id=v.entry_id WHERE v.revision=e.current_revision AND v.kind='policy' AND v.state='active' AND v.required=1"
    where=" AND (v.priority>? OR (v.priority=? AND v.entry_id>?))" if last else ""
    args=[last[0],last[0],last[1]] if last else []
    remaining=c.execute("SELECT count(*)"+base+where,args).fetchone()[0]
    rows=c.execute("SELECT v.entry_id,v.revision,v.priority,v.title,v.content_sha256,length(CAST(v.body AS BLOB)) AS body_bytes"+base+where+" ORDER BY v.priority,v.entry_id COLLATE BINARY LIMIT ?",args+[limit+1]).fetchall()
    more=len(rows)>limit;rows=rows[:limit];items=[];nextcur=None
    def cursor_after(row):
        return base64.urlsafe_b64encode(canonical({"cursor_version":1,"store_id":meta["store_id"],"incarnation":meta["incarnation_id"],"generation":meta["generation"],"query_sha256":qhash,"last_priority":row["priority"],"last_id":row["entry_id"]})).decode().rstrip("=")
    for index,row in enumerate(rows):
        body=c.execute("SELECT body FROM versions WHERE entry_id=? AND revision=?",(row["entry_id"],row["revision"])).fetchone()[0]
        full={"id":row["entry_id"],"revision":row["revision"],"priority":row["priority"],"title":row["title"],"body":body}
        after=more or index<len(rows)-1
        candidate=items+[full]
        candidate_cursor=cursor_after(row) if after else None
        result={"items":candidate,"has_more":after,"legacy_review_pending":bool(meta["legacy_review_pending"]),"total_remaining":remaining}
        envelope={"api_version":1,"op":"get","status":"OK","code":"OK","store_id":meta["store_id"],"generation":meta["generation"],"data":result,"warnings":[],"next":candidate_cursor,"response_bytes":0}
        if len(response_bytes(envelope))<=budget:
            items=candidate;nextcur=candidate_cursor;continue
        stub={"id":row["entry_id"],"revision":row["revision"],"priority":row["priority"],"title":row["title"],"body_omitted":True,"body_bytes":row["body_bytes"],"body_sha256":digest(body.encode("utf-8","strict"))}
        candidate=items+[stub];candidate_cursor=cursor_after(row) if after else None
        result={"items":candidate,"has_more":after,"legacy_review_pending":bool(meta["legacy_review_pending"]),"total_remaining":remaining}
        envelope.update({"data":result,"next":candidate_cursor})
        if len(response_bytes(envelope))>budget:
            if items:break
            raise Fault("BUDGET_TOO_SMALL")
        items=candidate;nextcur=candidate_cursor
        break
    has_more=nextcur is not None
    return {"items":items,"has_more":has_more,"legacy_review_pending":bool(meta["legacy_review_pending"]),"total_remaining":remaining},nextcur


def legacy_get(c,meta,p,budget):
    sid=p.get("source_id");offset=p.get("offset",0);cursor=p.get("cursor")
    if cursor:
        if "offset" in p or type(cursor)is not str or len(cursor)>2048:raise Fault("INVALID_CURSOR")
        try:
            cur=strict_json(base64.urlsafe_b64decode(cursor+"="*((4-len(cursor)%4)%4)))
            if cur.get("store_id")!=meta["store_id"] or cur.get("incarnation")!=meta["incarnation_id"]:raise Fault("STALE_CURSOR")
            if cur.get("part")!="legacy" or (sid is not None and sid!=cur.get("source_id")):raise Fault("INVALID_CURSOR")
            if cur.get("cursor_version")!=1 or type(cur.get("source_id")) is not str or not re.fullmatch(r"[0-9a-f]{32}",cur["source_id"]) or type(cur.get("offset_bytes")) is not int or cur["offset_bytes"]<0:raise Fault("INVALID_CURSOR")
            sid=cur["source_id"];offset=cur["offset_bytes"]
        except Fault:raise
        except Exception:raise Fault("INVALID_CURSOR")
    if type(sid)is not str or not is_int(offset) or offset<0:raise Fault("INVALID_PARAMS")
    r=c.execute("SELECT rowid,* FROM legacy_sources WHERE source_id=?",(sid,)).fetchone()
    if not r:raise Fault("NOT_FOUND")
    if cursor and cur.get("raw_sha256")!=r["raw_sha256"]:raise Fault("STALE_CURSOR")
    length=c.execute("SELECT length(raw_bytes) FROM legacy_sources WHERE source_id=?",(sid,)).fetchone()[0]
    if offset>length:raise Fault("INVALID_CURSOR")
    blob=c.blobopen("legacy_sources","raw_bytes",r["rowid"],readonly=True);hasher=hashlib.sha256()
    try:
        while True:
            block=blob.read(65536)
            if not block:break
            hasher.update(block)
    finally:blob.close()
    if hasher.hexdigest()!=r["raw_sha256"]:raise Fault("INTEGRITY_FAILED")
    blob=c.blobopen("legacy_sources","raw_bytes",r["rowid"],readonly=True)
    try:blob.seek(offset);chunk=blob.read(min(65536,max(1,budget//3)))
    finally:blob.close()
    nxt=offset+len(chunk);nextcur=None
    if nxt<length:nextcur=base64.urlsafe_b64encode(canonical({"cursor_version":1,"part":"legacy","store_id":meta["store_id"],"incarnation":meta["incarnation_id"],"source_id":sid,"raw_sha256":r["raw_sha256"],"offset_bytes":nxt,"position_unit":"byte"})).decode().rstrip("=")
    return {"source_id":sid,"source_kind":r["source_kind"],"relative_path":r["relative_path"],"raw_sha256":r["raw_sha256"],"declaration_state":r["declaration_state"],"declared_value_json":r["declared_value_json"],"declared_sha256":r["declared_sha256"],"integrity_state":r["integrity_state"],"source_mtime":r["source_mtime"],"imported_at":r["imported_at"],"full_bytes":length,"offset_bytes":offset,"data_base64":base64.b64encode(chunk).decode(),"next_offset_bytes":nxt if nxt<length else None},nextcur


def bootstrap_cursor_with_pending(cursor,pending):
    if cursor is None:return None
    try:
        data=strict_json(base64.urlsafe_b64decode(cursor+"="*((4-len(cursor)%4)%4)))
        data["bootstrap_pending"]=pending
        return base64.urlsafe_b64encode(canonical(data)).decode().rstrip("=")
    except Exception:raise Fault("INVALID_CURSOR")


def bootstrap(c,meta,budget,cursor=None):
    prior_pending=0
    if cursor is not None:
        try:
            prior=strict_json(base64.urlsafe_b64decode(cursor+"="*((4-len(cursor)%4)%4)))
            prior_pending=prior.get("bootstrap_pending",0)
            if not is_int(prior_pending) or prior_pending<0:raise Fault("INVALID_CURSOR")
        except Fault:raise
        except Exception:raise Fault("INVALID_CURSOR")
    items=[];complete_count=0;omitted_count=0;position=cursor;total=None
    while True:
        page,page_next=required_page(c,meta,1,position,budget);item=page["items"][0] if page["items"] else None
        if total is None:total=page["total_remaining"]
        if item is None:break
        omitted=item.get("body_omitted") is True
        candidate=items+[item]
        data={"guide_version":1,"guide":GUIDE,"items":candidate,"required_remaining":(total-complete_count),"legacy_review_pending":bool(meta["legacy_review_pending"])}
        base={"api_version":1,"op":"bootstrap","status":"OK","code":"OK","store_id":meta["store_id"],"generation":meta["generation"],"data":data,"warnings":[],"next":page_next,"response_bytes":0}
        if omitted or len(response_bytes(base))>budget:
            body=item.get("body")
            if not omitted:
                item={"id":item["id"],"revision":item["revision"],"priority":item["priority"],"title":item["title"],"body_omitted":True,"body_bytes":byte_len(body),"body_sha256":digest(body.encode("utf-8","strict"))}
                candidate=items+[item];data["items"]=candidate
                base["data"]=data
            if len(response_bytes(base))>budget:
                if not items:raise Fault("BUDGET_TOO_SMALL")
                break
            items=candidate
            omitted_count+=int(omitted)
            position=bootstrap_cursor_with_pending(page_next,prior_pending+omitted_count)
            break
        items=candidate;complete_count+=1;position=page_next
        if page_next is None:break
    if total is None:total=0
    remaining=prior_pending+total-complete_count
    data={"guide_version":1,"guide":GUIDE,"items":items,"required_remaining":remaining,"legacy_review_pending":bool(meta["legacy_review_pending"])}
    nextcur=position
    if meta["legacy_review_pending"]:code="MIGRATION_REVIEW_PENDING"
    elif remaining:code="REQUIRED_CONTEXT_PENDING"
    else:code="OK"
    return data,nextcur,code


def create_request_hash(params):
    return params


def maintain(home,host,pid,p,deadline=None):
    action=p.get("action")
    if action=="init":
        policies=p.get("initial_policies",[])
        if type(policies)is not list:raise Fault("INVALID_PARAMS")
        sid=initialize(home,host,pid,p.get("workspace_reference",""),policies,deadline)
        return "OK",{"store_id":sid},None,None
    raise Fault("INVALID_PARAMS","unknown maintain action")


def canonical_timestamp(value):
    if type(value)is not str:return False
    try:
        parsed=dt.datetime.fromisoformat(value.replace("Z","+00:00"))
        return parsed.tzinfo is not None and parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")==value
    except ValueError:return False


def validate_store(c,meta,check_terms=True,deadline=None):
    check_deadline(deadline)
    errors=set()
    if c.execute("PRAGMA integrity_check").fetchone()[0]!="ok":errors.add("INTEGRITY_FAILED")
    if c.execute("PRAGMA foreign_key_check").fetchone() is not None:errors.add("INTEGRITY_FAILED")
    if type(meta["generation"])is not int or meta["generation"]<0 or not re.fullmatch(r"[0-9a-f]{32}",meta["incarnation_id"]):errors.add("INTEGRITY_FAILED")
    legacy_ids={r[0] for r in c.execute("SELECT source_id FROM legacy_sources")}
    expected_terms=set()
    for e in c.execute("SELECT * FROM entries"):
        check_deadline(deadline)
        if not re.fullmatch(r"[0-9a-f]{32}",e["id"]) or not head_ok(c,e["id"]):errors.add("HEAD_INTEGRITY_FAILED")
    for r in c.execute("SELECT * FROM versions"):
        check_deadline(deadline)
        try:
            for column in ("aliases_json","tags_json","sources_json"):
                raw_value=r[column];parsed=strict_json(raw_value.encode("utf-8","strict"))
                if type(parsed)is not list or canonical(parsed).decode("utf-8")!=raw_value:raise ValueError()
            rec=validate_record(version_record(r))
            if canonical(rec)!=canonical(version_record(r)) or digest(canonical(rec))!=r["content_sha256"]:errors.add("INTEGRITY_FAILED")
            if not canonical_timestamp(r["updated_at"]):errors.add("INTEGRITY_FAILED")
            for source in rec["sources"]:
                if source["type"]=="legacy" and source["locator"] not in legacy_ids:errors.add("INTEGRITY_FAILED")
            for value in rec["aliases"]:expected_terms.add((r["entry_id"],r["revision"],"alias",value))
            for value in rec["tags"]:expected_terms.add((r["entry_id"],r["revision"],"tag",value))
        except (Fault,ValueError,TypeError,UnicodeError):errors.add("INTEGRITY_FAILED")
    for e in c.execute("SELECT id,created_at FROM entries"):
        check_deadline(deadline)
        if not canonical_timestamp(e["created_at"]):errors.add("HEAD_INTEGRITY_FAILED")
    for r in c.execute("SELECT request_id,operation,input_sha256,result_json,created_at FROM receipts"):
        check_deadline(deadline)
        try:
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}",r["request_id"]) or r["operation"]!="save" or not re.fullmatch(r"[0-9a-f]{64}",r["input_sha256"]) or not canonical_timestamp(r["created_at"]):raise ValueError()
            result=strict_json(r["result_json"].encode("utf-8"))
            if type(result)is not dict or set(result)!={"id","revision","generation","replayed"} or not re.fullmatch(r"[0-9a-f]{32}",result["id"]) or not is_int(result["revision"]) or result["revision"]<1 or not is_int(result["generation"]) or not 0<=result["generation"]<=meta["generation"] or result["replayed"] is not False:raise ValueError()
        except (Fault,ValueError,TypeError,UnicodeError):errors.add("INTEGRITY_FAILED")
    if check_terms:
        actual={(r["entry_id"],r["revision"],r["term_type"],r["value"]) for r in c.execute("SELECT entry_id,revision,term_type,value FROM terms")}
        if actual!=expected_terms:errors.add("INTEGRITY_FAILED")
    for r in c.execute("SELECT rowid,source_id,raw_sha256,declaration_state,declared_value_json,declared_sha256,integrity_state FROM legacy_sources"):
        check_deadline(deadline)
        h=hashlib.sha256();blob=c.blobopen("legacy_sources","raw_bytes",r["rowid"],readonly=True)
        try:
            while True:
                check_deadline(deadline)
                block=blob.read(65536)
                if not block:break
                h.update(block)
        finally:blob.close()
        if not re.fullmatch(r"[0-9a-f]{32}",r["source_id"]) or h.hexdigest()!=r["raw_sha256"]:errors.add("INTEGRITY_FAILED");continue
        state=r["declaration_state"];value=r["declared_value_json"];decl=r["declared_sha256"]
        if state=="missing":ok=value is None and decl is None and r["integrity_state"]=="untracked"
        else:
            try:
                val=strict_json(value.encode());encoded=canonical(val).decode();valid=type(val)is str and re.fullmatch(r"[0-9a-fA-F]{64}",val)
                expected_state="valid" if valid else "invalid";expected_decl=val if valid else None
                expected_integrity=("match" if val.lower()==r["raw_sha256"] else "mismatch") if valid else "mismatch"
                ok=encoded==value and state==expected_state and decl==expected_decl and r["integrity_state"]==expected_integrity
            except Exception:ok=False
        if not ok:errors.add("INTEGRITY_FAILED")
    ordered=sorted(errors)
    return {"valid":not ordered,"errors":ordered,"generation":meta["generation"],"checks_complete":True}


def reindex(c,meta,deadline=None):
    before=validate_store(c,meta,check_terms=False,deadline=deadline)
    if not before["valid"]:raise Fault(before["errors"][0],"reindex prevalidation")
    c.execute("BEGIN IMMEDIATE")
    try:
        c.execute("DELETE FROM terms")
        for r in c.execute("SELECT entry_id,revision,aliases_json,tags_json FROM versions"):
            check_deadline(deadline)
            for kind,col in (("alias","aliases_json"),("tag","tags_json")):
                vals=json.loads(r[col])
                for val in vals:c.execute("INSERT INTO terms VALUES(?,?,?,?)",(r["entry_id"],r["revision"],kind,val))
        generation_bump(c);updated=dbmeta(c);after=validate_store(c,updated,check_terms=True,deadline=deadline)
        if not after["valid"]:raise Fault(after["errors"][0],"reindex postvalidation")
        check_deadline(deadline)
        c.execute("COMMIT")
    except BaseException:
        if c.in_transaction:c.execute("ROLLBACK")
        raise
    return c.execute("SELECT generation FROM store_meta").fetchone()[0]


def migration_review_complete(c,meta,p,deadline=None):
    check_keys(p,{"action","phase","review_report_path","review_report_sha256"},{"target_store_id","deadline_sec"})
    if p["phase"]!="review-complete":raise Fault("INVALID_PARAMS")
    path=Path(p.get("review_report_path",""));expected=p.get("review_report_sha256")
    if type(expected)is not str or not re.fullmatch(r"[0-9a-f]{64}",expected) or not path.is_file() or path.stat().st_size>MAX_REQUEST:raise Fault("INVALID_PARAMS")
    check_deadline(deadline);before=path.stat();raw=path.read_bytes();after=path.stat();check_deadline(deadline)
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise Fault("SOURCE_CHANGED")
    if digest(raw)!=expected:raise Fault("INTEGRITY_FAILED")
    report=strict_json(raw)
    if type(report)is not dict or set(report)!={"report_version","store_id","incarnation_id","sources"} or report["report_version"]!=1 or report["store_id"]!=meta["store_id"] or report["incarnation_id"]!=meta["incarnation_id"] or type(report["sources"])is not list:raise Fault("INTEGRITY_FAILED")
    statuses={}
    for item in report["sources"]:
        check_deadline(deadline)
        if type(item)is not dict or set(item)!={"source_id","status","entry_ids","note"} or type(item["source_id"])is not str or item["status"] not in ("reviewed","held") or type(item["entry_ids"])is not list or any(type(e)is not str for e in item["entry_ids"]) or type(item["note"])is not str:raise Fault("INTEGRITY_FAILED")
        if item["source_id"] in statuses:raise Fault("INTEGRITY_FAILED")
        statuses[item["source_id"]]=item
    source_ids={r[0] for r in c.execute("SELECT source_id FROM legacy_sources")}
    if set(statuses)!=source_ids or any(item["status"]!="reviewed" for item in statuses.values()):raise Fault("MIGRATION_REVIEW_PENDING")
    for item in statuses.values():
        for eid in item["entry_ids"]:
            if not c.execute("SELECT 1 FROM entries WHERE id=?",(eid,)).fetchone():raise Fault("INTEGRITY_FAILED")
    c.execute("BEGIN IMMEDIATE")
    try:
        current=dbmeta(c)
        if current["incarnation_id"]!=meta["incarnation_id"] or current["generation"]!=meta["generation"]:raise Fault("STALE_CURSOR")
        if not current["legacy_review_pending"]:
            c.execute("ROLLBACK");return "NO_CHANGE",{"legacy_review_pending":False,"generation":current["generation"]},None
        c.execute("UPDATE store_meta SET legacy_review_pending=0 WHERE singleton=1 AND legacy_review_pending=1")
        generation_bump(c);check_deadline(deadline);c.execute("COMMIT")
        return "OK",{"legacy_review_pending":False,"generation":dbmeta(c)["generation"],"review_report_sha256":expected},None
    except BaseException:
        if c.in_transaction:c.execute("ROLLBACK")
        raise


def maintain_bound(c,meta,home,host,pid,p,deadline=None):
    check_deadline(deadline)
    action=p.get("action")
    optional={
        "status":{"budget_bytes"},"validate":{"budget_bytes","max_errors","deadline_sec"},"doctor":{"runtime_only","budget_bytes"},
        "bind":{"binding","expected_old_store_id"},"reindex":{"deadline_sec"},"backup":{"output_parent","deadline_sec"},
        "export":{"output_parent","deadline_sec"},"import":{"input_path","format","deadline_sec"},
        "recover":{"mode","deadline_sec"},"migrate":{"phase","source_root","source_format","review_report_path","review_report_sha256","target_store_id","deadline_sec"}}
    if action not in optional:raise Fault("INVALID_PARAMS","unknown maintain action")
    check_keys(p,{"action"},optional[action])
    if action=="bind":
        binding=p.get("binding");expected=p.get("expected_old_store_id")
        check_keys(binding,{"host","project_id","store_id","workspace_reference"})
        if binding["host"]!=host or binding["project_id"]!=pid or not re.fullmatch("[0-9a-f]{32}",binding["store_id"]):raise Fault("SCOPE_MISMATCH")
        if binding["store_id"]!=meta["store_id"]:raise Fault("SCOPE_MISMATCH")
        lock=acquire_lock(lock_path(home))
        try:
            cfg=config_read(home);matches=[b for b in cfg["bindings"] if b.get("host")==host and b.get("project_id")==pid]
            current=matches[0]["store_id"] if len(matches)==1 else None
            if current!=expected:raise Fault("BINDING_CONFLICT")
            cfg["bindings"]=[b for b in cfg["bindings"] if not (b.get("host")==host and b.get("project_id")==pid)];cfg["bindings"].append(binding);check_deadline(deadline);atomic_config(home,cfg)
        finally:release_lock(lock)
        return "OK",{"binding":binding,"previous_store_id":expected},None
    if action=="status":
        return "OK",{"schema_version":3,"store_id":meta["store_id"],"generation":meta["generation"],"entries":c.execute("SELECT count(*) FROM entries").fetchone()[0],"versions":c.execute("SELECT count(*) FROM versions").fetchone()[0],"required":c.execute("SELECT count(*) FROM current_records WHERE required=1").fetchone()[0],"legacy_sources":c.execute("SELECT count(*) FROM legacy_sources").fetchone()[0],"legacy_review_pending":bool(meta["legacy_review_pending"])},None
    if action=="validate":
        result=validate_store(c,meta,deadline=deadline)
        limit=p.get("max_errors",20)
        if not is_int(limit) or not 1<=limit<=100:raise Fault("INVALID_PARAMS")
        result["errors_total"]=len(result["errors"]);result["errors_truncated"]=len(result["errors"])>limit;result["errors"]=result["errors"][:limit]
        return ("OK" if result["valid"] else result["errors"][0]),result,None
    if action=="doctor":
        if "runtime_only" in p and type(p["runtime_only"]) is not bool:raise Fault("INVALID_PARAMS")
        if p.get("runtime_only") is True:raise Fault("INVALID_PARAMS","runtime_only requests must omit project context")
        return "OK",{"scope":"verified by adapter assertion","host":host,"project_id":pid,"store_id":meta["store_id"],"generation":meta["generation"],"runtime":{"python":sys.version.split()[0],"sqlite":sqlite3.sqlite_version,"isolated":bool(sys.flags.isolated),"dont_write_bytecode":bool(sys.dont_write_bytecode),"utf8_mode":sys.flags.utf8_mode},"sync_root_check":sync_root_report(home,config_read(home))},None
    if action=="reindex":
        generation=reindex(c,meta,deadline);return "OK",{"generation":generation,"reindexed":True},None
    if action=="migrate" and p.get("phase")=="review-complete":
        return migration_review_complete(c,meta,p,deadline)
    if action=="backup":
        parent=Path(p["output_parent"]) if p.get("output_parent") else Path(home)/"stores"/meta["store_id"] / "backups"
        parent=parent.resolve() if p.get("output_parent") else contained_path(parent,home)
        parent.mkdir(parents=True,exist_ok=True);snap=uuid.uuid4().hex;dest=parent/(snap+".sqlite")
        target=sqlite3.connect(dest)
        try:c.backup(target,pages=256)
        finally:target.close()
        check_deadline(deadline)
        check=sqlite3.connect(dest);ok=check.execute("PRAGMA integrity_check").fetchone()[0]=="ok" and not check.execute("PRAGMA foreign_key_check").fetchall();
        copied=check.execute("SELECT generation,store_id,incarnation_id,schema_version FROM store_meta WHERE singleton=1").fetchone();check.close()
        if not ok or copied is None:raise Fault("INTEGRITY_FAILED")
        check_deadline(deadline);size,sha=hash_file(dest,deadline=deadline);man={"complete":True,"format":1,"file":dest.name,"size_bytes":size,"sha256":sha,"host":host,"project_id":pid,"store_id":copied[1],"incarnation_id":copied[2],"generation":copied[0],"schema_version":copied[3]}
        mp=Path(str(dest)+".manifest.json");
        with open(mp,"xb") as f:f.write(canonical(man)+b"\n");f.flush();os.fsync(f.fileno())
        return "OK",{"snapshot_id":snap,"file":str(dest),"manifest":str(mp),"generation":copied[0],"sha256":sha},None
    if action=="export":
        parent=Path(p["output_parent"]) if p.get("output_parent") else Path(home)/"stores"/meta["store_id"] / "exports"
        parent=parent.resolve() if p.get("output_parent") else contained_path(parent,home)
        parent.mkdir(parents=True,exist_ok=True)
        out=parent/uuid.uuid4().hex;out.mkdir(exist_ok=False);files={}
        try:
            dbsnap=out/"snapshot.sqlite";dst=sqlite3.connect(dbsnap);c.backup(dst);dst.close()
            legacy_dir=out/"legacy";legacy_dir.mkdir()
            for name in ("entries.jsonl","versions.jsonl","receipts.jsonl","legacy_index.jsonl"):
                check_deadline(deadline)
                table=name.removesuffix(".jsonl")
                actual="legacy_sources" if table=="legacy_index" else table
                query="SELECT rowid,* FROM legacy_sources ORDER BY source_id" if actual=="legacy_sources" else "SELECT * FROM "+actual+" ORDER BY 1"
                rows=c.execute(query);target=out/name;line_hash=hashlib.sha256();line_size=0;count=0
                with open(target,"xb") as stream:
                    for row in rows:
                        check_deadline(deadline)
                        obj={k:row[k] for k in row.keys() if k not in ("raw_bytes","rowid")}
                        line=canonical(obj)+b"\n";stream.write(line);line_hash.update(line);line_size+=len(line);count+=1
                        if actual=="legacy_sources":
                            rawname="legacy/"+row["source_id"]+".bin";rawtarget=out/Path(rawname);rawhash=hashlib.sha256();rawsize=0;blob=c.blobopen("legacy_sources","raw_bytes",row["rowid"],readonly=True)
                            try:
                                with open(rawtarget,"xb") as rawstream:
                                    while True:
                                        check_deadline(deadline)
                                        block=blob.read(65536)
                                        if not block:break
                                        rawstream.write(block);rawhash.update(block);rawsize+=len(block)
                                    rawstream.flush();os.fsync(rawstream.fileno())
                            finally:blob.close()
                            if rawhash.hexdigest()!=row["raw_sha256"]:raise Fault("INTEGRITY_FAILED")
                            files[rawname]={"size_bytes":rawsize,"sha256":rawhash.hexdigest()}
                    stream.flush();os.fsync(stream.fileno())
                files[name]={"size_bytes":line_size,"sha256":line_hash.hexdigest(),"rows":count}
            snap_size,snap_hash=hash_file(dbsnap,deadline=deadline);files["snapshot.sqlite"]={"size_bytes":snap_size,"sha256":snap_hash}
            metadata={"format":1,"host":host,"project_id":pid,"store_id":meta["store_id"],"incarnation_id":meta["incarnation_id"],"generation":meta["generation"],"schema_version":SCHEMA_VERSION}
            raw=canonical(metadata)+b"\n";target=out/"metadata.json";check_deadline(deadline)
            with open(target,"xb") as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
            files["metadata.json"]={"size_bytes":len(raw),"sha256":digest(raw)}
            check_deadline(deadline);size,sha=write_readable_export(c,out/"readable.md",deadline);files["readable.md"]={"size_bytes":size,"sha256":sha}
            manifest={"complete":True,"format":1,"host":host,"project_id":pid,"store_id":meta["store_id"],"incarnation_id":meta["incarnation_id"],"generation":meta["generation"],"schema_version":SCHEMA_VERSION,"files":files}
            check_deadline(deadline)
            with open(out/"MANIFEST.json","xb") as f:f.write(canonical(manifest)+b"\n");f.flush();os.fsync(f.fileno())
            return "OK",{"export_dir":str(out),"generation":meta["generation"],"file_count":len(files)+1,"manifest_sha256":digest((out/"MANIFEST.json").read_bytes())},None
        except BaseException:
            # Keep the incomplete new directory visible for diagnosis; it has no complete marker.
            raise
    if action=="recover":
        if p.get("mode")!="sqlite_journal":raise Fault("INVALID_PARAMS")
        integrity=c.execute("PRAGMA integrity_check").fetchone()[0];foreign=c.execute("PRAGMA foreign_key_check").fetchall();valid=validate_store(c,meta,deadline=deadline)
        if integrity!="ok" or foreign or not valid["valid"]:return "INTEGRITY_FAILED",{"recovery":"sqlite_open_completed","integrity_check":integrity,"foreign_key_errors":len(foreign),"validation":valid},None
        journal=Path(str(root_path(home,meta["store_id"])/"memory.sqlite")+"-journal")
        contained_path(journal,root_path(home,meta["store_id"]))
        if journal.exists():
            check_deadline(deadline);c.execute("BEGIN IMMEDIATE")
            try:
                c.execute("UPDATE store_meta SET generation=generation+1 WHERE singleton=1");c.execute("UPDATE store_meta SET generation=generation-1 WHERE singleton=1");check_deadline(deadline);c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:c.execute("ROLLBACK")
                raise
            meta=dbmeta(c);valid=validate_store(c,meta,deadline=deadline)
            if not valid["valid"]:raise Fault(valid["errors"][0],"post-recovery validation")
        return "OK",{"recovery":"sqlite_open_completed","integrity_check":integrity,"foreign_key_errors":0,"validation":valid},None
    if action=="import":
        if p.get("format") not in ("sqlite","export"):raise Fault("INVALID_PARAMS","format must be sqlite or export")
        source=Path(p.get("input_path",""));export_root=None;export_files=None;manifest_path=Path(str(source)+".manifest.json")
        if source.is_dir():
            if p["format"]!="export":raise Fault("INVALID_PARAMS")
            export_root=source.resolve()
            manifest_path=source/"MANIFEST.json"
            if not contained_path(manifest_path,source).is_file() or manifest_path.stat().st_size>MAX_REQUEST:raise Fault("INVALID_PARAMS")
            check_deadline(deadline);em=strict_json(manifest_path.read_bytes())
            required_files={"snapshot.sqlite","metadata.json","readable.md","entries.jsonl","versions.jsonl","receipts.jsonl","legacy_index.jsonl"}
            if em.get("complete") is not True or em.get("format")!=1 or em.get("host")!=host or em.get("project_id")!=pid or em.get("schema_version")!=SCHEMA_VERSION or type(em.get("files")) is not dict or not required_files<=set(em["files"]):raise Fault("INTEGRITY_FAILED","export manifest fields")
            if inventory_package(source,deadline)!=(set(em["files"])|{"MANIFEST.json"}):raise Fault("INTEGRITY_FAILED","export file set mismatch")
            metadata_path=source/"metadata.json"
            if metadata_path.stat().st_size>MAX_REQUEST:raise Fault("INTEGRITY_FAILED","export metadata too large")
            metadata=strict_json(metadata_path.read_bytes())
            if metadata!={k:em.get(k) for k in ("format","host","project_id","store_id","incarnation_id","generation","schema_version")}:raise Fault("INTEGRITY_FAILED","export metadata mismatch")
            for rel,item in em.get("files",{}).items():
                check_deadline(deadline)
                if type(rel)is not str or "\\" in rel or type(item)is not dict or set(item)-{"size_bytes","sha256","rows"}:raise Fault("INTEGRITY_FAILED","export entry type")
                rp=Path(rel);f=(source/rp).resolve()
                if rp.is_absolute() or ".." in rp.parts or not is_within(f,source.resolve()):raise Fault("INTEGRITY_FAILED","export path")
                if not f.is_file() or type(item.get("size_bytes")) is not int or f.stat().st_size!=item["size_bytes"]:raise Fault("INTEGRITY_FAILED","export file size")
                h=hashlib.sha256()
                with open(f,"rb") as stream:
                    for block in iter(lambda:stream.read(65536),b""):check_deadline(deadline);h.update(block)
                if h.hexdigest()!=item.get("sha256"):raise Fault("INTEGRITY_FAILED","export file hash")
            export_files=em["files"]
            source=source/"snapshot.sqlite"
            snapinfo=em["files"]["snapshot.sqlite"]
            manifest={"complete":True,"format":1,"file":"snapshot.sqlite","size_bytes":snapinfo["size_bytes"],"sha256":snapinfo["sha256"],"host":em.get("host"),"project_id":em.get("project_id"),"store_id":em.get("store_id"),"incarnation_id":em.get("incarnation_id"),"generation":em.get("generation"),"schema_version":em.get("schema_version")}
        else:
            if p["format"]!="sqlite":raise Fault("INVALID_PARAMS")
            if not source.is_file() or not manifest_path.is_file() or manifest_path.stat().st_size>MAX_REQUEST:raise Fault("INVALID_PARAMS")
            check_deadline(deadline);manifest=strict_json(manifest_path.read_bytes())
        if not source.is_file() or manifest.get("complete") is not True or manifest.get("format")!=1 or manifest.get("file")!=source.name or manifest.get("size_bytes")!=source.stat().st_size or manifest.get("host")!=host or manifest.get("project_id")!=pid or type(manifest.get("store_id")) is not str:raise Fault("INTEGRITY_FAILED")
        source_hash=hashlib.sha256()
        with open(source,"rb") as stream:
            for block in iter(lambda:stream.read(65536),b""):check_deadline(deadline);source_hash.update(block)
        if manifest.get("sha256")!=source_hash.hexdigest():raise Fault("INTEGRITY_FAILED","source snapshot hash")
        sid=uuid.uuid4().hex;root=root_path(home,sid);root.mkdir(parents=True,exist_ok=False);target=root/"memory.sqlite"
        db=None
        try:
            with open(source,"rb") as src,open(target,"xb") as dst:
                while True:
                    check_deadline(deadline);block=src.read(65536)
                    if not block:break
                    dst.write(block)
                dst.flush();os.fsync(dst.fileno())
            copied_hash=hashlib.sha256()
            with open(target,"rb") as stream:
                for block in iter(lambda:stream.read(65536),b""):check_deadline(deadline);copied_hash.update(block)
            if target.stat().st_size!=manifest["size_bytes"] or copied_hash.hexdigest()!=manifest["sha256"]:raise Fault("SOURCE_CHANGED")
            db=sqlite3.connect(target);db.row_factory=sqlite3.Row;db.execute("PRAGMA foreign_keys=ON")
            if deadline is not None:db.set_progress_handler(lambda:int(time.monotonic()>=deadline),1000)
            info=db.execute("SELECT host_kind,project_id,store_id,incarnation_id,generation,schema_version FROM store_meta WHERE singleton=1").fetchone()
            if not info or info[0]!=host or info[1]!=pid or info[2]!=manifest.get("store_id") or info[3]!=manifest.get("incarnation_id") or info[4]!=manifest.get("generation") or info[5]!=manifest.get("schema_version"):raise Fault("SCOPE_MISMATCH","snapshot metadata does not match manifest")
            db.execute("BEGIN IMMEDIATE");db.execute("UPDATE store_meta SET store_id=?,incarnation_id=? WHERE singleton=1",(sid,uuid.uuid4().hex));db.commit()
            if db.execute("PRAGMA integrity_check").fetchone()[0]!="ok" or db.execute("PRAGMA foreign_key_check").fetchall():raise Fault("INTEGRITY_FAILED","snapshot SQLite checks")
            checkmeta=validate_schema(db,host,pid,sid);valid=validate_store(db,checkmeta,deadline=deadline)
            if not valid["valid"]:raise Fault(valid["errors"][0],"import snapshot validation")
            if export_root is not None:
                rows=db.execute("SELECT rowid,source_id,raw_sha256 FROM legacy_sources ORDER BY source_id").fetchall();seen=set()
                for row in rows:
                    check_deadline(deadline)
                    filename="legacy/"+row["source_id"]+".bin";info=export_files.get(filename)
                    if not info:raise Fault("INTEGRITY_FAILED","legacy export entry missing")
                    rawpath=export_root/Path(filename);blob=db.blobopen("legacy_sources","raw_bytes",row["rowid"],readonly=True);rawhash=hashlib.sha256();size=0
                    try:
                        with open(rawpath,"rb") as stream:
                            while True:
                                check_deadline(deadline)
                                left=blob.read(65536);right=stream.read(65536)
                                if left!=right:raise Fault("INTEGRITY_FAILED","legacy raw export differs from snapshot")
                                if not left:break
                                rawhash.update(left);size+=len(left)
                    finally:blob.close()
                    if size!=info.get("size_bytes") or rawhash.hexdigest()!=row["raw_sha256"] or rawhash.hexdigest()!=info.get("sha256"):raise Fault("INTEGRITY_FAILED","legacy raw hash mismatch")
                    seen.add(filename)
                if {name for name in export_files if name.startswith("legacy/") and name.endswith(".bin")}!=seen:raise Fault("INTEGRITY_FAILED","legacy export file set mismatch")
            reindex(db,checkmeta,deadline)
            return "OK",{"stage_store_id":sid,"stage_root":str(root),"binding_changed":False},None
        except BaseException:
            raise
        finally:
            if db is not None:db.close()
    raise Fault("INVALID_PARAMS","maintain operation not implemented")


def run(req, home):
    started=time.monotonic()
    home=Path(home).resolve()
    if type(req)is not dict or set(req)-{"api_version","op","context","params"} or not {"api_version","op","params"}<=set(req):raise Fault("INVALID_REQUEST")
    if type(req["api_version"])is not int or req["api_version"]!=API_VERSION:raise Fault("INVALID_REQUEST")
    op=req["op"]
    if op not in OPS:raise Fault("INVALID_REQUEST")
    params=req["params"]
    if type(params)is not dict:raise Fault("INVALID_PARAMS")
    runtime_only=(op=="maintain" and params.get("action")=="doctor" and params.get("runtime_only") is True)
    if not runtime_only and not runtime_minimums_met():raise Fault("RUNTIME_UNSUPPORTED")
    normal=(op!="maintain" or params.get("action") in {"status","doctor"})
    deadline=started+NORMAL_DEADLINE_SEC if normal else started+60
    if op=="maintain" and "deadline_sec" in params:
        seconds=params["deadline_sec"]
        if not is_int(seconds) or not 1<=seconds<=600:raise Fault("INVALID_PARAMS","deadline_sec must be an integer from 1 to 600")
        requested=started+seconds
        deadline=min(deadline,requested) if normal else requested
    if op in ("bootstrap","get","search") or (op=="maintain" and params.get("action") in {"status","validate","doctor"}):
        default=4096 if op=="bootstrap" else 8192
        budget=params.get("budget_bytes",default)
        if not is_int(budget) or not 2048<=budget<=MAX_OUTPUT:raise Fault("INVALID_PARAMS","budget_bytes")
    if op=="maintain" and params.get("action")=="doctor" and params.get("runtime_only") is True:
        if "context" in req and req["context"] is not None:raise Fault("INVALID_PARAMS","runtime_only doctor must not claim a project scope")
        data={"scope":None,"project_confirmed":False,"python":sys.version.split()[0],"sqlite":sqlite3.sqlite_version,
              "isolated":bool(sys.flags.isolated),"dont_write_bytecode":bool(sys.dont_write_bytecode),"utf8_mode":sys.flags.utf8_mode,
              "minimums_met":runtime_minimums_met()}
        if not data["minimums_met"]:raise Fault("RUNTIME_UNSUPPORTED")
        return op,"OK",None,None,data,None,[]
    if "context" not in req:raise Fault("SCOPE_MISMATCH")
    host,pid=scope(req)
    if op=="maintain" and params.get("action")=="init":
        code,data,nextcur,store_id=maintain(home,host,pid,params,deadline)
        return op,code,store_id,None,data,nextcur,[]
    cfg=config_read(home)
    check_deadline(deadline)
    if not (op=="maintain" and params.get("action")=="doctor"):
        ensure_local_root(home,cfg.get("sync_roots",[]))
    if op=="maintain" and params.get("action")=="bind":
        binding=params.get("binding",{});sid=binding.get("store_id")
        if binding.get("host")!=host or binding.get("project_id")!=pid or type(sid)is not str:raise Fault("SCOPE_MISMATCH")
    elif op=="maintain" and params.get("action")=="migrate" and params.get("phase")=="review-complete" and "target_store_id" in params:
        sid=params["target_store_id"]
        if type(sid)is not str or not re.fullmatch(r"[0-9a-f]{32}",sid):raise Fault("INVALID_PARAMS")
    else:
        binding=binding_for(cfg,host,pid);sid=binding["store_id"]
    if op=="maintain" and params.get("action")=="migrate" and params.get("phase")=="stage":
        code,data,nextcur,stage_id=create_migration_stage(home,host,pid,params,deadline)
        return op,code,stage_id,1,data,nextcur,[]
    db=root_path(home,sid)/"memory.sqlite"
    contained_path(db,home)
    writable=op=="save" or (op=="maintain" and (params.get("action") in ("reindex","recover") or (params.get("action")=="migrate" and params.get("phase")=="review-complete")))
    c=connect(db,readonly=not writable)
    try:
        if deadline is not None:c.set_progress_handler(lambda: int(time.monotonic()>=deadline),1000)
        if not writable:c.execute("BEGIN")
        meta=validate_schema(c,host,pid,sid)
        if op=="bootstrap":data,nextcur,code=bootstrap(c,meta,params.get("budget_bytes",4096),params.get("cursor"));check_deadline(deadline);return op,code,sid,meta["generation"],data,nextcur,[]
        if op=="search":
            budget=params.get("budget_bytes",8192)
            if not is_int(budget) or not 2048<=budget<=32768:raise Fault("INVALID_PARAMS")
            data,nextcur=search(c,meta,params,budget);check_deadline(deadline);return op,"OK",sid,meta["generation"],data,nextcur,[]
        if op=="get":
            data,nextcur=get(c,meta,params,params.get("budget_bytes",8192));check_deadline(deadline);return op,"OK",sid,meta["generation"],data,nextcur,[]
        if op=="save":
            code,data,_=save(c,sid,params,deadline);meta=dbmeta(c);return op,code,sid,meta["generation"],data,None,[]
        if op=="maintain":
            code,data,nextcur=maintain_bound(c,meta,home,host,pid,params,deadline)
            meta=dbmeta(c)
            if params.get("action") in {"status","validate","doctor","recover"}:check_deadline(deadline)
            return op,code,sid,meta["generation"],data,nextcur,[]
        raise Fault("INVALID_REQUEST")
    except sqlite3.OperationalError as exc:
        if "interrupt" in str(exc).lower() and deadline is not None and time.monotonic()>=deadline:raise Fault("TIME_BUDGET_EXCEEDED") from exc
        raise
    finally:c.close()


def execute(raw,home):
    op=None;sid=None;gen=None;warnings=[]
    try:
        if len(raw)>MAX_REQUEST:raise Fault("INPUT_TOO_LARGE")
        req=strict_json(raw)
        if type(req)is dict:op=req.get("op")
        op,code,sid,gen,data,nextcur,warnings=run(req,home)
    except Fault as exc:
        code=exc.code;data=None;nextcur=None
        if exc.hint:warnings=[{"code":"DETAIL","hint":exc.hint[:256]}]
    except (ValueError,UnicodeError,TypeError) as exc:
        code="INVALID_REQUEST";data=None;nextcur=None
    except (OSError,sqlite3.Error) as exc:
        code="IO_ERROR" if isinstance(exc,OSError) else sqlite_error_code(exc)
        if isinstance(exc,sqlite3.Error):warnings=[{"code":"DETAIL","hint":(getattr(exc,"sqlite_errorname",type(exc).__name__)+": "+str(exc))[:180]}]
        data=None;nextcur=None
    if code not in EXIT:code="INTEGRITY_FAILED";data=None;nextcur=None
    status="INCOMPLETE" if code in INCOMPLETE else "ERROR" if EXIT[code]!=0 else "OK"
    out={"api_version":1,"op":op,"status":status,"code":code,"store_id":sid,"generation":gen,"data":data,"warnings":warnings[:MAX_WARNINGS],"next":nextcur,"response_bytes":0}
    try:raw=response_bytes(out)
    except Exception:
        fallback={"api_version":1,"op":None,"status":"ERROR","code":"RESPONSE_ENCODING_ERROR","store_id":None,"generation":None,"data":None,"warnings":[],"next":None,"response_bytes":0}
        return response_bytes(fallback),EXIT["RESPONSE_ENCODING_ERROR"]
    budget=None
    if isinstance(locals().get("req"),dict) and isinstance(req.get("params"),dict):
        budget=req["params"].get("budget_bytes",4096 if op=="bootstrap" else 8192)
    if len(raw)>MAX_OUTPUT or (type(budget)is int and len(raw)>budget):
        code="BUDGET_TOO_SMALL";status="ERROR"
        out={"api_version":1,"op":op,"status":status,"code":code,"store_id":sid,"generation":gen,"data":{"minimum_bytes":len(raw)},"warnings":[],"next":None,"response_bytes":0}
        raw=response_bytes(out)
    return raw,EXIT.get(code,4)


def main(argv=None):
    ap=argparse.ArgumentParser(add_help=True);source=ap.add_mutually_exclusive_group();source.add_argument("--request-file");source.add_argument("--stdin",action="store_true");ap.add_argument("--data-home",required=True)
    ns=ap.parse_args(argv)
    try:
        if ns.request_file:
            with open(ns.request_file,"rb") as stream:raw=stream.read(MAX_REQUEST+1)
        else:raw=sys.stdin.buffer.read(MAX_REQUEST+1)
        out,code=execute(raw,ns.data_home);sys.stdout.buffer.write(out);sys.stdout.buffer.flush();return code
    except Exception:
        fallback={"api_version":1,"op":None,"status":"ERROR","code":"IO_ERROR","store_id":None,"generation":None,"data":None,"warnings":[],"next":None,"response_bytes":0}
        sys.stdout.buffer.write(response_bytes(fallback));return 4


if __name__=="__main__":raise SystemExit(main())

