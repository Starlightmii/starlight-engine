"""Owner-private, bounded, durable typed-chat receipt store.

SQLite WAL/FULL: https://www.sqlite.org/wal.html
The admission transaction commits before the HTTP handler dispatches work.
A crash after admission is always uncertain; it never authorizes replay.
Response encryption uses the installed cryptography AESGCM implementation.
"""
from collections import OrderedDict
from contextlib import contextmanager
import fcntl
import json
import logging
import os
from pathlib import Path
import sqlite3
import stat
import threading
import time

from chat_receipts import Receipts, valid, default_index, _summary, MAX_RESULT_BYTES

log=logging.getLogger(__name__)
REPLY_TTL=24*3600
ID_TTL=7*24*3600
MAX_ROWS=8192
MAX_RUNNING=64
MAX_BODY_BYTES=32*1024*1024
MAX_DB_BYTES=64*1024*1024
MAX_HOT=64

def _private_dir(path):
    path.mkdir(mode=0o700,parents=True,exist_ok=True)
    st=path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:
        raise RuntimeError("Receipt directory is not owner-private")

def _private_fd(path,flags,mode=0o600):
    fd=os.open(path,flags|os.O_NOFOLLOW|os.O_NONBLOCK,mode)
    st=os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or st.st_nlink!=1:
        os.close(fd)
        raise RuntimeError("Receipt file is not owner-private")
    return fd

def _sync_dir(path):
    fd=os.open(path,os.O_DIRECTORY|os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)

class DurableReceipts:
    def __init__(self,*,index=None,wall_clock=time.time):
        self.legacy=Path(index) if index is not None else default_index()
        self.folder=self.legacy.parent/"chat-receipts"
        self.path=self.folder/"receipts.sqlite3"
        self.wall=wall_clock
        self.lock=threading.RLock()
        self.lockfd=None
        self.ok=False
        self.cipher=None
        self.hot=OrderedDict()
        try:
            _private_dir(self.folder)
            self.lockfd=_private_fd(self.folder/"owner.lock",os.O_CREAT|os.O_RDWR)
            fcntl.flock(self.lockfd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            fd=_private_fd(self.path,os.O_CREAT|os.O_RDWR)
            os.close(fd)
            self._initialize()
            self._load_cipher()
            self.ok=True
        except (OSError,RuntimeError,sqlite3.Error,ValueError,TypeError):
            log.warning("Durable chat receipt admission unavailable; refusing new identified requests")
            self.close()

    def close(self):
        self.ok=False
        if self.lockfd is not None:
            os.close(self.lockfd)
            self.lockfd=None

    def __del__(self):
        if getattr(self,"lockfd",None) is not None:
            self.close()

    @contextmanager
    def _db(self,*,write=False,init=False):
        db=sqlite3.connect(self.path,timeout=1,isolation_level=None)
        try:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA busy_timeout=1000")
            if init and db.execute("PRAGMA journal_mode=WAL").fetchone()[0]!="wal":
                raise RuntimeError("WAL unavailable")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA wal_autocheckpoint=256")
            db.execute("PRAGMA journal_size_limit=8388608")
            db.execute("PRAGMA secure_delete=ON")
            if init:
                page=db.execute("PRAGMA page_size").fetchone()[0]
                db.execute("PRAGMA max_page_count="+str(MAX_DB_BYTES//page))
            if write:db.execute("BEGIN IMMEDIATE")
            yield db
            if write:db.commit()
        except BaseException:
            if db.in_transaction:db.rollback()
            raise
        finally:db.close()

    def _initialize(self):
        with self._db(write=True,init=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS receipts(
                id TEXT PRIMARY KEY, state TEXT NOT NULL,
                created REAL NOT NULL, updated REAL NOT NULL,
                code INTEGER, outcome TEXT, task_id TEXT, body BLOB)""")
            db.execute("CREATE INDEX IF NOT EXISTS receipts_updated ON receipts(updated)")
            db.execute("CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY,v TEXT NOT NULL)")
            if not db.execute("SELECT 1 FROM settings WHERE k='legacy_imported'").fetchone():
                # Migrate the old fence without deleting or rewriting it.
                prior=Receipts(index=self.legacy,wall_clock=self.wall)
                if not prior.index_ok:raise RuntimeError("Legacy receipt index corrupt")
                for ident,row in prior.rows.items():
                    stamp=self.wall()-max(0,prior.clock()-row["updated"])
                    meta=row.get("summary",{})
                    db.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?,?,?,?,?,NULL)",
                               (ident,row["state"],stamp,stamp,meta.get("http_status"),meta.get("outcome"),meta.get("task_id")))
                db.execute("INSERT INTO settings VALUES('legacy_imported','1')")
            # We cannot prove that a crashed turn performed no effects.
            db.execute("UPDATE receipts SET state='interrupted',updated=? WHERE state='running'",(self.wall(),))
            self._prune(db,self.wall())

    def _load_cipher(self):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            key_path=self.folder/"response.key"
            try:
                fd=_private_fd(key_path,os.O_RDONLY)
            except FileNotFoundError:
                with self._db() as db:
                    if db.execute("SELECT 1 FROM receipts WHERE body IS NOT NULL LIMIT 1").fetchone():
                        raise RuntimeError("Existing response encryption key missing")
                fd=_private_fd(key_path,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
                try:
                    key=AESGCM.generate_key(bit_length=256)
                    if os.write(fd,key)!=len(key):raise OSError("Short key write")
                    os.fsync(fd)
                finally:os.close(fd)
                _sync_dir(self.folder)
                fd=_private_fd(key_path,os.O_RDONLY)
            with os.fdopen(fd,"rb") as f:key=f.read(33)
            if len(key)!=32:raise RuntimeError("Invalid receipt key length")
            self.cipher=AESGCM(key)
        except (ImportError,OSError,RuntimeError,ValueError):
            # Never write plaintext when encryption is unavailable.
            log.warning("Encrypted chat reply persistence unavailable; retaining metadata only")
            self.cipher=None

    @staticmethod
    def _prune(db,now):
        db.execute("DELETE FROM receipts WHERE state!='running' AND updated<=?",(now-ID_TTL,))
        db.execute("UPDATE receipts SET state='finished_metadata',body=NULL WHERE body IS NOT NULL AND updated<=?",(now-REPLY_TTL,))

    @staticmethod
    def _aad(ident,code):
        return ("starlight-receipt-v1:"+ident+":"+str(code)).encode()

    def reserve(self,ident):
        if not valid(ident):return "invalid"
        with self.lock:
            if not self.ok:return "unavailable"
            try:
                now=self.wall()
                with self._db(write=True) as db:
                    self._prune(db,now)
                    if db.execute("SELECT 1 FROM receipts WHERE id=?",(ident,)).fetchone():return "duplicate"
                    n,running=db.execute("SELECT count(*),sum(state='running') FROM receipts").fetchone()
                    if n>=MAX_ROWS or (running or 0)>=MAX_RUNNING:return "full"
                    db.execute("INSERT INTO receipts(id,state,created,updated) VALUES(?,'running',?,?)",(ident,now,now))
                self.hot.pop(ident,None)
                return "accepted"
            except (sqlite3.Error,OSError,RuntimeError):
                return "unavailable"

    def finish(self,ident,code,payload):
        if not valid(ident):return
        summary=_summary(code,payload) if isinstance(payload,dict) else {}
        raw=None;body=None
        try:
            data=json.dumps(payload,ensure_ascii=False,default=str).encode()
            if len(data)<=MAX_RESULT_BYTES and isinstance(payload,dict):
                raw=data
                if self.cipher is not None:
                    nonce=os.urandom(12)
                    body=nonce+self.cipher.encrypt(nonce,raw,self._aad(ident,code))
        except (ValueError,TypeError,RecursionError,OverflowError):
            pass
        with self.lock:
            if not self.ok:return
            now=self.wall()
            owned=False
            try:
                with self._db(write=True) as db:
                    row=db.execute("SELECT state FROM receipts WHERE id=?",(ident,)).fetchone()
                    if not row or row["state"]!="running":return
                    owned=True
                    self._prune(db,now)
                    if body is not None:
                        used=db.execute("SELECT coalesce(sum(length(body)),0) FROM receipts").fetchone()[0]
                        if used+len(body)>MAX_BODY_BYTES:
                            for prior in db.execute("SELECT id,length(body) n FROM receipts WHERE body IS NOT NULL ORDER BY updated").fetchall():
                                db.execute("UPDATE receipts SET body=NULL,state='finished_metadata' WHERE id=?",(prior["id"],))
                                used-=prior["n"]
                                if used+len(body)<=MAX_BODY_BYTES:break
                        if len(body)>MAX_BODY_BYTES:body=None
                    state="finished" if body is not None else "finished_metadata"
                    db.execute("UPDATE receipts SET state=?,updated=?,code=?,outcome=?,task_id=?,body=? WHERE id=?",
                               (state,now,summary.get("http_status"),summary.get("outcome"),summary.get("task_id"),body,ident))
            except (sqlite3.Error,OSError,RuntimeError):
                # The durable admission remains fenced even if completion
                # persistence fails. Do not claim a durable terminal state.
                log.warning("Chat receipt final persistence failed")
            if owned and raw is not None:
                self.hot[ident]=(now,code,raw)
                self.hot.move_to_end(ident)
                while len(self.hot)>MAX_HOT:self.hot.popitem(last=False)

    def lookup(self,ident):
        if not valid(ident):return None
        with self.lock:
            now=self.wall()
            hot=self.hot.get(ident)
            if hot and now-hot[0]<REPLY_TTL:
                return {"request_id":ident,"request_state":"finished","http_status":hot[1],"result":json.loads(hot[2])}
            self.hot.pop(ident,None)
            if not self.ok:return {"request_id":ident,"request_state":"unavailable"}
            try:
                with self._db() as db:
                    row=db.execute("SELECT state,updated,code,outcome,task_id,body FROM receipts WHERE id=?",(ident,)).fetchone()
                if not row or (row["state"]!="running" and now-row["updated"]>=ID_TTL):return None
                state=row["state"]
                view={"request_id":ident,"request_state":state}
                if state=="finished" and row["body"] is not None and now-row["updated"]<REPLY_TTL and self.cipher is not None:
                    try:
                        body=row["body"]
                        raw=self.cipher.decrypt(body[:12],body[12:],self._aad(ident,row["code"]))
                        return {**view,"http_status":row["code"],"result":json.loads(raw)}
                    except Exception:
                        log.warning("Encrypted chat reply could not be recovered")
                if state in ("finished","finished_metadata"):
                    view["request_state"]="finished_metadata"
                    view["receipt"]={k:v for k,v in (("http_status",row["code"]),("outcome",row["outcome"]),("task_id",row["task_id"])) if v is not None}
                return view
            except (sqlite3.Error,OSError,RuntimeError):
                return {"request_id":ident,"request_state":"unavailable"}
