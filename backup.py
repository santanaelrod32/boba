"""Stage 6: encrypted, compressed copies of data/tips.db (free: local folder, optionally your own bot chat).
The key lives in the OS keychain. Write the recovery key down once: python monitor.py backup-key"""
import gzip, shutil, sqlite3, time
from pathlib import Path
from cryptography.fernet import Fernet

def new_key():
    return Fernet.generate_key().decode()

def make_backup(db_path, out_dir, key, keep=14, now=None):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / ".snapshot.db"
    src, dst = sqlite3.connect(str(db_path)), sqlite3.connect(str(tmp))
    src.backup(dst)  # consistent copy even while the monitor is writing
    dst.close(); src.close()
    blob = Fernet(key.encode() if isinstance(key, str) else key).encrypt(gzip.compress(tmp.read_bytes()))
    tmp.unlink()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time()))
    out = out_dir / f"tips-{stamp}.db.gz.enc"
    out.write_bytes(blob)
    for old in sorted(out_dir.glob("tips-*.db.gz.enc"))[:-keep]:
        old.unlink()
    return out

def restore_backup(enc_path, db_path, key):
    """Decrypts, checks integrity, keeps a copy of the current DB, then swaps it in."""
    db_path = Path(db_path)
    data = gzip.decompress(Fernet(key.encode() if isinstance(key, str) else key).decrypt(Path(enc_path).read_bytes()))
    tmp = db_path.with_name(db_path.name + ".restore-tmp")
    tmp.write_bytes(data)
    con = sqlite3.connect(str(tmp))
    ok = con.execute("PRAGMA integrity_check").fetchone()[0]
    con.close()
    if ok != "ok":
        tmp.unlink()
        raise ValueError("backup failed the integrity check")
    if db_path.exists():
        shutil.copy2(db_path, db_path.with_name(f"{db_path.stem}.before-restore-{int(time.time())}.db"))
    for ext in ("-wal", "-shm"):
        side = Path(str(db_path) + ext)
        if side.exists():
            side.unlink()
    tmp.replace(db_path)
    return db_path
