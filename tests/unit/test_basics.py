"""設定、密碼、資料庫"""
import sqlite3

import pytest


def test_instance_ip_mapping():
    from app.config import build_ip, cfg, instance_ip
    assert instance_ip(cfg.vmid_min) == "10.10.1.2"
    assert instance_ip(cfg.vmid_min + 249) == "10.10.1.251"
    assert instance_ip(cfg.vmid_min + 250) == "10.10.2.2"
    assert build_ip(cfg.template_vmid_min).startswith("10.10.255.")


def test_password_hash_roundtrip():
    from app.security import hash_password, random_password, verify_password
    h = hash_password("s3cret")
    assert h.startswith("scrypt$")
    assert verify_password("s3cret", h)
    assert not verify_password("wrong", h)
    assert hash_password("s3cret") != h          # 每次 salt 不同
    pw = random_password(12)
    assert len(pw) == 12 and pw.isalnum()


def test_db_init_sets_schema_version(appdb):
    conn = sqlite3.connect(appdb.DB_PATH)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == appdb.SCHEMA_VERSION
    cols = {r[1] for r in conn.execute("PRAGMA table_info(accounts)")}
    assert "participant_code" in cols and "student_id" not in cols
    appdb.init()                                   # 可以重複執行
    assert conn.execute("PRAGMA user_version").fetchone()[0] == appdb.SCHEMA_VERSION


def test_db_refuses_legacy_database(appdb, tmp_path, monkeypatch):
    legacy = tmp_path / "old.db"
    conn = sqlite3.connect(legacy)
    conn.execute("CREATE TABLE accounts (id INTEGER PRIMARY KEY, username TEXT, student_id TEXT)")
    conn.commit()
    monkeypatch.setattr(appdb, "DB_PATH", legacy)
    with pytest.raises(SystemExit, match="舊版"):
        appdb.init()


def test_settings_defaults_and_override(appdb):
    assert appdb.get_setting("max_running") == 1
    assert appdb.get_setting("site_title") == "Linux 實作能力檢驗系統"
    appdb.set_setting("notice", "hello")
    assert appdb.get_setting("notice") == "hello"
    assert appdb.all_settings()["notice"] == "hello"
    appdb.set_setting("notice", "")


def test_db_upgrade_adds_tester_column(tmp_path, monkeypatch):
    """已部署的資料庫（版本 3）升級後：原有帳號保留，而且都不是測試帳號"""
    import sqlite3
    from app import db
    path = tmp_path / "old.db"
    old = "".join(x for x in db.SCHEMA.splitlines(True) if "is_tester" not in x and "score_cap" not in x)
    conn = sqlite3.connect(path)
    conn.executescript(old + "PRAGMA user_version=3; INSERT INTO accounts(username,password_hash) VALUES('lab001','x');"
                       "INSERT INTO qsets(name) VALUES('old');")
    conn.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init()
    db.init()                                                        # 再啟動一次不會重複升級
    row = db.one("SELECT username, is_tester FROM accounts")
    assert row == {"username": "lab001", "is_tester": 0}
    assert db.one("SELECT score_cap FROM qsets")["score_cap"] == 0       # 原有題組不限總分
    assert db.query("PRAGMA user_version")[0]["user_version"] == db.SCHEMA_VERSION


def test_ip_allowed():
    from app.security import ip_allowed
    private = "10.0.0.0/8, 172.16.0.0/12，192.168.0.0/16"
    for ip in ("10.1.2.3", "172.16.0.1", "172.31.255.254", "192.168.5.2", "::ffff:192.168.1.1"):
        assert ip_allowed(ip, private), ip
    for ip in ("172.32.0.1", "172.15.0.1", "8.8.8.8", "11.0.0.1", "192.169.0.1", "::1", "", None, "x"):
        assert not ip_allowed(ip, private), ip
    assert ip_allowed("8.8.8.8", "") and ip_allowed(None, " , ")
    with pytest.raises(ValueError):
        ip_allowed("10.0.0.1", "10.0.0.0/99")


def test_login_limiter():
    from app.security import LoginLimiter
    now = [1000.0]
    m = LoginLimiter(limit=3, window=300, max_keys=5, clock=lambda: now[0])
    for _ in range(3):
        assert m.wait("lab001", "1.1.1.1") == 0
        m.failed("lab001", "1.1.1.1")
        now[0] += 10
    assert m.wait(" lab001 ", "1.1.1.1") == 270            # 從最早的失敗算起
    assert m.wait("lab001", "2.2.2.2") == 0                # 其他來源、其他帳號不受影響
    assert m.wait("lab002", "1.1.1.1") == 0
    now[0] += 269.5
    assert m.wait("lab001", "1.1.1.1") == 1
    now[0] += 1
    assert m.wait("lab001", "1.1.1.1") == 0                # 過期後可以再試
    for ip in ("a", "b"):
        for _ in range(3):
            m.failed("u", ip)
    m.clear("u", "a")
    assert m.wait("u", "a") == 0 and m.wait("u", "b") > 0
    m.clear("u")
    assert m.wait("u", "b") == 0
    for i in range(50):
        m.failed(f"x{i}", "c")
    assert len(m._fails) <= 5
