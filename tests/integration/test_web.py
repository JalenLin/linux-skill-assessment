"""整合測試：mock 模式的完整網站（不連 PVE）。

mock 終端機輸入 `mock-pass [檢查id ...]` 會讓之後的檢查通過那些項目，用來模擬「作答」。
"""
from __future__ import annotations

import csv
import io
from pathlib import Path
import re
import time

import pytest
import requests

from conftest import ADMIN_PASSWORD
from helpers import Admin, Participant, flash, t

Q = "example-hello"
Q2 = "hello-two"
QK = "example-k8s"          # 多節點範例題
QN = "example-net"
CJK = re.compile(r"[一-鿿]")


def visible_text(html: str) -> str:
    """頁面上看得到的文字；語言選單裡的語言名稱（例如「繁體中文」）本來就用該語言顯示，不算"""
    html = re.sub(r"<script.*?</script>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html).replace("繁體中文", "")


@pytest.fixture(scope="module")
def admin(server):
    a = Admin(server, ADMIN_PASSWORD)
    for qid in (Q, Q2, QK, QN):
        j = a.build(qid, timeout=60)
        assert j["template"]["status"] == "ready" and j["selftest"]["ok"], j
    return a


_n = [0]


@pytest.fixture
def person(server, admin):
    """產生一個已綁定編號的作答者"""
    def make(prefix=None):
        _n[0] += 1
        prefix = prefix or f"t{_n[0]:02d}x"
        u, pw = next(iter(admin.generate(prefix, 1).items()))
        p = Participant(server, u, pw)
        p.username = u
        p.code = f"C{_n[0]:04d}"
        r = p.bind(p.code)
        assert r.status_code == 303, r.text
        return p
    return make


def _scores(admin, sid) -> dict[str, list[str]]:
    rows = list(csv.reader(io.StringIO(admin.get(f"/admin/scores.csv?set={sid}").text.lstrip("﻿"))))
    return {r[0]: r for r in rows[1:]}


# ---------------- 後台 ----------------
def test_admin_requires_login(server):
    import requests
    r = requests.get(server + "/admin", allow_redirects=False)
    assert r.status_code in (302, 303) and "/admin/login" in r.headers["location"]
    assert requests.post(server + "/admin/login", data={"username": "admin", "password": "nope"},
                         allow_redirects=False).status_code != 303


def test_overview_getting_started_before_any_set(admin):
    """還沒有題組時，成績總覽顯示「開始使用」步驟（不跳到題組頁）。必須在其他測試建立題組之前執行。"""
    r = admin.get("/admin", allow_redirects=False)
    assert r.status_code == 200
    assert "開始使用" in r.text and "已建置 4 / 4 題" in r.text and 'href="/admin/sets"' in r.text
    admin.s.cookies.set("lang", "en")
    try:
        r = admin.get("/admin")
        assert "Getting started" in r.text and "(4 / 4 questions built)" in r.text
        assert not CJK.findall(visible_text(r.text))
    finally:
        admin.s.cookies.set("lang", "zh-TW")


def test_admin_pages_render(admin):
    sid = admin.create_set("Pages", "practice")
    admin.add_question(sid, Q)
    pages = ["/admin", f"/admin?set={sid}", "/admin/sets", f"/admin/sets/{sid}", "/admin/summary",
             "/admin/accounts", "/admin/accounts/print", "/admin/instances", "/admin/settings",
             "/admin/questions", f"/admin/questions/{Q}", f"/admin/scores.csv?set={sid}", "/admin/summary.csv"]
    for lang in ("zh-TW", "en"):
        admin.s.cookies.set("lang", lang)
        for path in pages:
            r = admin.get(path)
            assert r.status_code == 200, (lang, path, r.status_code)
    admin.s.cookies.set("lang", "zh-TW")


def test_english_admin_has_no_untranslated_text(admin):
    """英文介面不應出現中文（使用者資料除外；題目頁會顯示原始檔案，不檢查）"""
    admin.s.cookies.set("lang", "en")
    try:
        for path in ["/admin", "/admin/sets", "/admin/summary", "/admin/accounts", "/admin/instances",
                     "/admin/settings", "/admin/questions"]:
            text = visible_text(admin.get(path).text)
            assert not CJK.findall(text), (path, sorted(set(re.findall(r"\S*[一-鿿]+\S*", text)))[:10])
    finally:
        admin.s.cookies.set("lang", "zh-TW")


def test_settings_save(admin):
    r = admin.post("/admin/settings", data={"site_title": "My Lab", "notice": "hi", "max_running": "1",
                                            "idle_stop_min": "30", "max_instances": "1000",
                                            "code_pattern": "^[A-Za-z0-9]{4,20}$", "default_lang": "zh-TW"})
    assert r.status_code == 303
    assert "My Lab" in admin.get("/admin/settings").text
    bad = admin.post("/admin/settings", data={"site_title": "My Lab", "code_pattern": "([", "max_running": "1",
                                              "idle_stop_min": "30", "max_instances": "1000"})
    assert flash(bad) == "編號格式正規表示式錯誤"
    admin.post("/admin/settings", data={"site_title": "Linux 實作能力檢驗系統", "notice": "", "max_running": "1",
                                        "idle_stop_min": "30", "max_instances": "1000",
                                        "code_pattern": "^[A-Za-z0-9]{4,20}$", "default_lang": "zh-TW"})


def test_login_attempts_limited(server, admin):
    ip = lambda x: {"X-Forwarded-For": x}
    post = lambda path, u, pw, src: requests.post(server + path, data={"username": u, "password": pw},
                                                  headers=ip(src), allow_redirects=False)
    accs = admin.generate("lim", 2)
    (u, pw), (u2, pw2) = accs.items()
    for _ in range(9):
        assert post("/login", u, "wrong", "198.51.100.1").status_code == 401
    assert post("/login", u, pw, "198.51.100.1").status_code == 303            # 成功會歸零
    for _ in range(10):
        assert post("/login", u, "wrong", "198.51.100.1").status_code == 401
    r = post("/login", u, pw, "198.51.100.1")
    assert r.status_code == 429 and "請 5 分鐘後再試" in r.text and 0 < int(r.headers["Retry-After"]) <= 300
    assert post("/login", u, pw, "198.51.100.2").status_code == 303            # 本人從別的地方仍能登入
    assert post("/login", u2, pw2, "198.51.100.1").status_code == 303          # 同一個 IP 的其他人不受影響
    admin.post(f"/admin/accounts/{admin.account_id(u)}/resetpw")
    assert post("/login", u, admin.accounts()[u]["password"], "198.51.100.1").status_code == 303
    for _ in range(10):
        assert post("/admin/login", "admin", "錯誤", "198.51.100.3").status_code == 401
    assert post("/admin/login", "admin", ADMIN_PASSWORD, "198.51.100.3").status_code == 429
    assert post("/admin/login", "admin", ADMIN_PASSWORD, "198.51.100.4").status_code == 303


def test_admin_allowed_sources(server, admin, person):
    """不在清單內的來源看不到後台（登入頁、已登入、不存在的頁面都一樣是 404），作答者頁面不受影響"""
    save = lambda v: admin.post("/admin/settings", data={"site_title": "Linux 實作能力檢驗系統", "admin_allow": v, "max_running": "1",
                                "idle_stop_min": "30", "max_instances": "1000",   # 沒帶的欄位會存成 1，影響後面的測試
                                "code_pattern": "^[A-Za-z0-9]{4,20}$", "default_lang": "zh-TW"})
    p = person()
    out = {"X-Forwarded-For": "203.0.113.9"}       # 測試網站信任 127.0.0.1 的代理標頭
    inside = {"X-Forwarded-For": "192.168.5.5"}
    assert "格式錯誤" in flash(save("10.0.0.0/8, abc"))
    assert "不包含你目前的 IP（127.0.0.1）" in flash(save("10.0.0.0/8"))
    assert requests.get(server + "/admin/login", headers=out).status_code == 200      # 沒存進去 = 不限制
    try:
        assert flash(save("127.0.0.1, 192.168.0.0/16")) == "已儲存"
        for path in ("/admin", "/admin/login", "/admin/accounts.csv", "/admin/nope"):
            assert admin.get(path, headers=out, allow_redirects=False).status_code == 404, path
        assert requests.post(server + "/admin/login", headers=out,
                             data={"username": "admin", "password": ADMIN_PASSWORD}).status_code == 404
        assert requests.get(server + "/admin/login", headers=inside).status_code == 200
        assert admin.get("/admin", headers=inside).status_code == 200
        assert requests.get(server + "/login", headers=out).status_code == 200
        assert p.get("/", headers=out).status_code == 200
    finally:
        assert flash(save("")) == "已儲存"
    assert requests.get(server + "/admin/login", headers=out).status_code == 200


# ---------------- 帳號 ----------------
def test_csv_import_validates_codes(admin):
    data = ("username,password,code,note\n"
            "imp01,,IMP0001,ok\n"
            "imp02,,../evil,bad path\n"
            "imp03,,a/b,bad path\n"
            "imp04,,IMP0001,duplicate code\n"
            "imp01,,IMP0009,duplicate user\n"
            "imp05,secret12,,no code\n")
    r = admin.post("/admin/accounts/import", files={"file": ("a.csv", data.encode())})
    msg = flash(r)
    assert msg.startswith("已匯入 2 個帳號"), msg
    assert "../evil" in msg and "a/b" in msg and "IMP0001" in msg
    accs = admin.accounts()
    assert accs["imp01"]["code"] == "IMP0001"
    assert accs["imp05"]["password"] == "secret12" and accs["imp05"]["code"] == ""


def test_bind_flow(server, admin):
    u, pw = next(iter(admin.generate("bindt", 1).items()))
    p = Participant(server, u, pw)
    assert p.get("/", allow_redirects=False).headers["location"].endswith("/bind")
    assert "不一致" in p.post("/bind", data={"participant_code": "B0001", "participant_code2": "B0002"}).text
    assert "格式不正確" in p.bind("../x").text
    assert "格式不正確" in p.bind("ab").text                             # 太短
    admin.post("/admin/accounts/import", files={"file": ("a.csv", b"taken1,,TAKEN01,\n")})
    assert "已被其他帳號使用" in p.bind("TAKEN01").text
    assert p.bind("B0001").status_code == 303
    assert admin.accounts()[u]["code"] == "B0001"


def test_login_rejects_wrong_password(server, admin):
    import requests
    u = next(iter(admin.generate("wrongpw", 1)))
    r = requests.post(server + "/login", data={"username": u, "password": "nope"}, allow_redirects=False)
    assert r.status_code != 303


# ---------------- 練習 ----------------
def test_practice_flow(admin, person):
    sid = admin.create_set("Practice A", "practice")
    admin.add_question(sid, Q)
    p = person()
    page = p.get(f"/s/{sid}").text
    assert f"/s/{sid}/q/{Q}" in page and "練習不計入測驗成績" in page
    j = p.api(sid, Q, "start")
    assert j["ok"], j
    assert p.get(f"/s/{sid}/q/{Q}").status_code == 200
    assert p.get(f"/s/{sid}/q/{Q}/term").status_code == 200

    r = p.check(sid, Q)                                     # 還沒作答：0 分
    assert r["status"] == "done" and r["score"] == 0 and len(r["items"]) == 3

    term = p.terminal(sid, Q)
    assert "MOCK" in term.read(until="$ ")
    term.send("mock-pass page\r")
    term.read(until="$ ")
    r = p.check(sid, Q)
    assert r["score"] == 6 and [i["passed"] for i in r["items"]] == [True, False, False]
    term.send("mock-pass\r")
    term.read(until="$ ")
    term.close()
    assert p.check(sid, Q)["score"] == 10

    assert admin.get(f"/admin?set={sid}").status_code == 200   # 後台成績
    assert _scores(admin, sid)[p.code][-1] == "10"


def test_recycle_accounts(server, admin, person):
    """回收帳號：舊的登入立即失效、紀錄與成績清空、環境重新預先建立，下一個人重新綁定編號"""
    import requests
    sid = admin.create_set("Recycle set", "practice", cooldown_sec="0")
    admin.add_question(sid, Q)
    p = person("rcy")
    assert p.api(sid, Q, "start")["ok"]
    assert p.check(sid, Q)["status"] == "done"
    aid = admin.account_id(p.username)
    pw = admin.accounts()[p.username]["password"]
    assert p.code in _scores(admin, sid)
    page = admin.get("/admin/accounts").text
    assert f'data-user="{p.username}"' in page and 'action="/admin/accounts/recycle"' in page

    assert flash(admin.post("/admin/accounts/recycle", data={"aid": str(aid)})) == "請輸入 RECYCLE 確認"
    assert flash(admin.post("/admin/accounts/recycle", data={"confirm": "RECYCLE"})) == "請先勾選要回收的帳號"
    assert p.get("/").status_code == 200                                  # 還沒回收：照常

    r = admin.post("/admin/accounts/recycle", data={"aid": str(aid), "confirm": "RECYCLE", "reprepare": "on"})
    assert flash(r).startswith("開始回收 1 個帳號")
    r = p.get("/", allow_redirects=False)                                 # 舊的登入立即失效
    assert r.status_code == 303 and r.headers["location"].endswith("/login")

    s = requests.Session()                                                # 完成後才能用原密碼登入
    for _ in range(60):
        r = s.post(server + "/login", data={"username": p.username, "password": pw}, allow_redirects=False)
        if r.status_code == 303:
            break
        time.sleep(1)
    assert r.status_code == 303 and r.headers["location"].endswith("/bind")   # 下一個人要重新綁定編號
    assert "完成：刪除 1、重新建立 1、失敗 0" in admin.get("/admin/accounts").text
    assert p.code not in _scores(admin, sid)                              # 上一個人的成績已清除
    assert s.post(server + "/bind", data={"participant_code": "NEXT0001", "participant_code2": "NEXT0001"},
                  allow_redirects=False).status_code == 303
    assert s.get(f"{server}/api/s/{sid}/q/{Q}/runs").json()["runs"] == []
    html = admin.get(f"/admin/participant/{aid}").text                   # 環境已重新預先建立（未啟動）
    assert "NEXT0001" in html and "stopped" in html


def _from(server, ip: str, username: str, password: str):
    """從另一個來源 IP（127.0.0.x，模擬另一台電腦）登入"""
    import requests
    from requests.adapters import HTTPAdapter

    class Src(HTTPAdapter):
        def init_poolmanager(self, *a, **kw):
            kw["source_address"] = (ip, 0)
            return super().init_poolmanager(*a, **kw)
    s = requests.Session()
    s.mount("http://", Src())
    assert s.post(server + "/login", data={"username": username, "password": password},
                  allow_redirects=False).status_code == 303
    return s


def test_ip_comparison(server, admin):
    """IP 比對：A 的帳號被另一台電腦（.2）登入、又回到 A 的電腦；同一台電腦（.2）也登入了 B 的帳號"""
    sid = admin.create_set("IP set", "practice")
    admin.add_question(sid, Q)
    accs = admin.generate("ipx", 3)
    (ua, pa), (ub, pb), (uc, pc) = sorted(accs.items())
    home = {ua: "127.0.0.5", ub: "127.0.0.3", uc: "127.0.0.4"}            # 各自的電腦
    codes = {}
    for i, (u, pw) in enumerate(sorted(accs.items())):
        s = _from(server, home[u], u, pw)
        codes[u] = f"IPX{i:04d}"
        assert s.post(server + "/bind", data={"participant_code": codes[u], "participant_code2": codes[u]},
                      allow_redirects=False).status_code == 303
        s.get(f"{server}/s/{sid}")
    _from(server, "127.0.0.2", ua, pa).get(f"{server}/s/{sid}")          # 別人的電腦登入 A
    _from(server, "127.0.0.5", ua, pa).get(f"{server}/s/{sid}")          # 又回到 A 的電腦：來回切換
    _from(server, "127.0.0.2", ub, pb).get(f"{server}/s/{sid}")          # 同一台別人的電腦登入 B

    class P:
        def __init__(self, u): self.code = codes[u]
    a, b, c = P(ua), P(ub), P(uc)
    html = admin.get(f"/admin/sets/{sid}/ips").text
    shared = html.split("同一個 IP 有多個帳號", 1)[1].split("同一個帳號有多個 IP", 1)[0]
    assert "127.0.0.2" in shared and a.code in shared and b.code in shared and c.code not in shared
    multi = html.split("同一個帳號有多個 IP", 1)[1].split("全部參與者", 1)[0]
    assert a.code in multi and b.code in multi and c.code not in multi
    row_a = multi.split(a.code, 1)[1].split("</tr>", 1)[0]
    assert '<b class="bad">2</b>' in row_a                                # .5 → .2 → .5：切換 2 次（比 IP 數多）
    assert "127.0.0.4" in html.split("全部參與者", 1)[1]
    assert f'href="/admin/sets/{sid}/ips"' in admin.get(f"/admin?set={sid}").text   # 成績總覽的連結
    admin.s.cookies.set("lang", "en")
    try:
        text = visible_text(admin.get(f"/admin/sets/{sid}/ips").text)
        assert not CJK.findall(text), sorted(set(re.findall(r"\S*[一-鿿]+\S*", text)))[:10]
    finally:
        admin.s.cookies.set("lang", "zh-TW")


def test_tester_account(server, admin, person):
    """測試帳號：不綁編號就能試做未公開的測驗；別人看不到、練習不受影響、成績不列入任何統計"""
    student = person("tstu")
    u, old_pw = next(iter(admin.generate("tester", 1).items()))
    aid = admin.account_id(u)
    spare = next(iter(admin.generate("tspare", 1)))
    old = Participant(server, u, old_pw)                              # 標記前就登入的人
    # 已綁定編號的帳號不能標記
    assert "已綁定編號" in flash(admin.post(f"/admin/accounts/{admin.account_id(student.username)}/tester"))
    assert "已設為測試帳號" in flash(admin.post(f"/admin/accounts/{aid}/tester"))
    pw = admin.accounts()[u]["password"]
    assert pw != old_pw                                              # 舊紙條上的密碼失效、舊登入被登出
    assert old.get("/", allow_redirects=False).headers["location"] == "/login"
    assert f"<code>{u}</code>" not in (slips := admin.get("/admin/accounts/print").text) and f"<code>{spare}</code>" in slips
    tester = Participant(server, u, pw)

    prac = admin.create_set("tester-prac")
    admin.add_question(prac, Q)
    exam = admin.create_set("tester-exam", "assessment", visible=None, start_at=t(days=3), end_at=t(days=3, hours=2))
    admin.add_question(exam, Q)
    notime = admin.create_set("tester-notime", "assessment", visible=None)   # 還沒設定時間的草稿
    admin.add_question(notime, Q2)
    done = admin.create_set("tester-done", "practice", visible=None, start_at=t(days=-2), end_at=t(days=-1))
    admin.add_question(done, Q)

    # 作答者：看不到，直接打網址或 API 也不行；測試帳號：看得到、不用綁定
    assert "tester-exam" not in student.get("/").text
    assert student.get(f"/s/{exam}", allow_redirects=False).status_code == 303
    assert not student.api(exam, Q, "start")["ok"]
    home = tester.get("/", allow_redirects=False)
    assert home.status_code == 200 and "tester-exam" in home.text and "None" not in visible_text(home.text)
    page = tester.get(f"/s/{exam}").text
    assert "這個題組目前未公開" in page and f"/s/{exam}/q/{Q}" in page

    # 測試帳號完整試做：開題、終端機、檢查
    assert tester.api(exam, Q, "start")["ok"]
    assert u in tester.get(f"/s/{exam}/q/{Q}").text
    term = tester.terminal(exam, Q)
    term.read(timeout=2)
    term.send("mock-pass\r")
    term.read(timeout=2)
    term.close()
    r = tester.check(exam, Q)
    assert r["status"] == "done" and r["score"] == r["max_score"] > 0
    assert tester.api(notime, Q2, "start")["ok"]
    assert not tester.api(done, Q, "start")["ok"]                    # 已結束的題組和作答者一樣不能作答
    assert student.api(prac, Q, "start")["ok"]                       # 別人的練習沒有被暫停

    # 不列入：成績總覽、匯出、IP 比對、預先建立；作答者頁仍查得到
    for path in (f"/admin?set={exam}", f"/admin/scores.csv?set={exam}", f"/admin/sets/{exam}/ips",
                 f"/admin/summary?sets={exam}", f"/admin/summary.csv?sets={exam}"):
        assert u not in admin.get(path).text, path
    assert "tester-exam" in admin.get(f"/admin/participant/{aid}").text
    admin.post(f"/admin/sets/{prac}/prewarm", data={"all_accounts": "on"})
    def prac_users():
        rows = re.findall(r"<tr>.*?</tr>", admin.get("/admin/instances").text, re.S)
        return {m for r in rows if "tester-prac" in r for m in re.findall(r"/admin/participant/(\d+)", r)}
    sid2 = str(admin.account_id(spare))
    for _i in range(40):
        if sid2 in prac_users():
            break
        time.sleep(0.5)
    assert sid2 in prac_users() and str(aid) not in prac_users()     # 未綁定的一般帳號有建立，測試帳號沒有

    # 真的測驗進行中：作答者被導向測驗，測試帳號仍看得到列表，但練習一樣暫停
    live = admin.create_set("tester-live", "assessment", start_at=t(minutes=-5), end_at=t(hours=1))
    admin.add_question(live, Q2)
    assert student.get("/", allow_redirects=False).headers["location"] == f"/s/{live}"
    assert tester.get("/", allow_redirects=False).status_code == 200
    assert not tester.api(prac, Q, "start")["ok"]
    admin.save_set(live, name="tester-live", mode="assessment", start_at=t(hours=-2), end_at=t(minutes=-1))
    # 最終校驗不含測試帳號
    admin.save_set(exam, name="tester-exam", mode="assessment", start_at=t(hours=-2), end_at=t(minutes=-1))
    assert " 0 " in flash(admin.post(f"/admin/sets/{exam}/final"))

    # 英文介面沒有漏翻
    tester.get("/lang/en")
    en = tester.get(f"/s/{notime}").text.replace("tester-notime", "")
    assert "Test account" in en and not CJK.search(visible_text(en).replace("hello-two", "")), visible_text(en)

    # 有試做紀錄：不能直接取消，回收後恢復成一般帳號
    assert "回收帳號" in flash(admin.post(f"/admin/accounts/{aid}/untester"))
    admin.post("/admin/accounts/recycle", data={"aid": str(aid), "confirm": "RECYCLE", "new_password": "on"})
    for _i in range(30):
        npw = admin.accounts()[u]["password"]
        if npw != pw:
            break
        time.sleep(1)
    again = Participant(server, u, npw)
    assert again.get("/", allow_redirects=False).headers["location"] == "/bind"
    # 沒有紀錄的可以直接取消
    admin.post(f"/admin/accounts/{aid}/tester")
    assert "已取消測試帳號" in flash(admin.post(f"/admin/accounts/{aid}/untester"))
    for sid, name in ((prac, "tester-prac"), (exam, "tester-exam"), (notime, "tester-notime"),
                      (done, "tester-done"), (live, "tester-live")):
        admin.delete_set(sid, name)


def test_score_cap(admin, person):
    """總分上限：題目合計超過上限時，各處總分都封頂；CSV 另列未封頂總分"""
    p = person("cap")
    prac = admin.create_set("cap-set", score_cap="12")
    for q in (Q, Q2):
        admin.add_question(prac, q)                              # 各 10 分，合計 20
    page = p.get(f"/s/{prac}").text
    assert "題目共 20 分，總分最多計 12 分" in page and "<b>0</b> / 12</span>" in page

    def solve(q):
        assert p.api(prac, q, "start")["ok"]
        term = p.terminal(prac, q)
        term.read(timeout=1)
        term.send("mock-pass\r")
        term.read(timeout=1)
        term.close()
        assert p.check(prac, q)["score"] == 10

    solve(Q)
    assert _scores(admin, prac)[p.code][-2:] == ["10", "10"]      # 還沒到上限：照實計
    solve(Q2)
    page = p.get(f"/s/{prac}").text
    assert "<b>12</b> / 12</span>" in page and "（各題合計 20 分）" in page
    rows = list(csv.reader(io.StringIO(admin.get(f"/admin/scores.csv?set={prac}").text.lstrip("\ufeff"))))
    assert rows[0][-2:] == ["總分(/12)", "未封頂總分(/20)"]
    assert next(r for r in rows if r[0] == p.code)[-2:] == ["12", "20"]
    ov = admin.get(f"/admin?set={prac}").text
    assert "<b>12</b>" in ov and "(20)</span>" in ov and "總分最多計 12 分" in ov
    rows = list(csv.reader(io.StringIO(admin.get(f"/admin/summary.csv?sets={prac}").text.lstrip("\ufeff"))))
    assert rows[0][4] == "cap-set 得分(/12)" and next(r for r in rows if r[0] == p.code)[-1] == "12"

    # 複製題組沿用上限；不合法的值不會存；清空 = 不限，畫面和 CSV 恢復原樣
    r = admin.post("/admin/sets/create", data={"name": "cap-copy", "mode": "assessment", "copy_from": str(prac)})
    copy = int(re.search(r"/admin/sets/(\d+)", r.headers["location"]).group(1))
    assert 'name="score_cap" value="12"' in admin.get(f"/admin/sets/{copy}").text
    for bad in ("abc", "-1", "nan"):
        assert "總分上限必須是" in flash(admin.save_set(prac, name="cap-set", score_cap=bad))
    en = admin.get(f"/admin/sets/{copy}", cookies={"lang": "en"}).text
    assert "Total score cap" in en and "(counted up to 12)" in en
    admin.save_set(prac, name="cap-set", score_cap="")
    page = p.get(f"/s/{prac}").text
    assert "<b>20</b> / 20</span>" in page and "最多計" not in page
    assert "未封頂" not in admin.get(f"/admin/scores.csv?set={prac}").text
    admin.delete_set(copy, "cap-copy")
    admin.delete_set(prac, "cap-set")


def test_deleted_set_leaves_no_activity(admin, person):
    """刪掉最新的題組再建一個會拿到同一個編號：舊題組的活動不能算到新題組（出席、IP 比對、題目分析）"""
    p = person("reuse")
    old = admin.create_set("reuse-old")
    admin.add_question(old, Q)
    p.get(f"/s/{old}")
    assert "參加 1 人" in admin.get(f"/admin/sets/{old}/analysis").text
    assert "已刪除" in flash(admin.delete_set(old, "reuse-old"))
    new = admin.create_set("reuse-new")
    assert new == old                                             # 編號真的被重用，這個測試才有意義
    assert "參加 0 人" in admin.get(f"/admin/sets/{new}/analysis").text
    assert p.code not in admin.get(f"/admin/sets/{new}/ips").text
    assert _scores(admin, new)[p.code][2] == "缺"
    admin.delete_set(new, "reuse-new")


def test_question_analysis(admin, person):
    """題目分析：從成績總覽進入，數字、排序、CSV、英文介面；看不到別的題組"""
    a, b = person("ana"), person("anb")
    sid = admin.create_set("ana-set")
    for q in (Q, Q2):
        admin.add_question(sid, q)
    assert f'href="/admin/sets/{sid}/analysis"' in admin.get(f"/admin?set={sid}").text
    assert "沒有人檢查過" in admin.get(f"/admin/sets/{sid}/analysis").text          # 還沒有任何紀錄也能開
    for p in (a, b):
        assert p.api(sid, Q, "start")["ok"]
    term = a.terminal(sid, Q)
    term.read(timeout=1)
    term.send("mock-pass\r")
    term.read(timeout=1)
    term.close()
    assert a.check(sid, Q)["score"] == 10
    assert b.check(sid, Q)["score"] < 10
    rows = list(csv.DictReader(io.StringIO(admin.get(f"/admin/sets/{sid}/analysis.csv").text.lstrip("\ufeff"))))
    r1, r2 = (next(r for r in rows if r["題目"] == q) for q in (Q, Q2))
    assert (r1["參加人數"], r1["開題人數"], r1["選題率(%)"], r1["滿分率(%)"], r1["滿分前檢查次數中位數"]) == ("2", "2", "100", "50", "1")
    assert float(r1["解題時間中位數(分)"]) < 5 and float(r1["終端機時間中位數(分)"]) < 5 and r1["沒過的人數"] == "1"
    assert (r2["開題人數"], r2["滿分率(%)"], r2["解題時間中位數(分)"]) == ("0", "", "")
    page = admin.get(f"/admin/sets/{sid}/analysis?sort=hard&testers=1").text
    assert "參加 2 人" in page and "<b>50%</b>" in page and "1/2 人沒過" in page and "目前包含測試帳號" in page
    en = visible_text(admin.get(f"/admin/sets/{sid}/analysis", cookies={"lang": "en"}).text)
    assert "Question analysis" in en and not CJK.findall(en), CJK.findall(en)[:10]
    assert "題組不存在" in flash(admin.get("/admin/sets/99999/analysis", allow_redirects=False))
    assert requests.get(f"{admin.base}/admin/sets/{sid}/analysis", allow_redirects=False).status_code == 303
    admin.delete_set(sid, "ana-set")


def test_print_slips_url_choice(admin, tmp_path):
    """列印帳密紙條：網址可以改（預設目前網址，留空印橫線：提前列印、現場 IP 不同時用），每張紙條一個網址欄位"""
    import shutil, subprocess
    admin.generate("slip", 2)
    html = admin.get("/admin/accounts/print").text
    assert 'id="url"' in html and 'id="url-here"' in html
    assert html.count('class="slip-url"') >= 2 and "slip001" in html
    if shutil.which("node"):                                              # 內嵌的程式至少語法正確
        js = html.split("<script>\n(function", 1)[1].split("</script>", 1)[0]
        f = tmp_path / "slip.js"
        f.write_text("(function" + js)
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


def test_check_cooldown(admin, person):
    sid = admin.create_set("Cooldown", "practice", cooldown_sec="60")
    admin.add_question(sid, Q)
    p = person()
    assert p.api(sid, Q, "start")["ok"]
    assert p.api(sid, Q, "check")["ok"]
    time.sleep(1.5)
    j = p.api(sid, Q, "check")
    assert not j["ok"] and "秒" in j["error"]


def test_hidden_and_closed_sets(admin, person):
    hidden = admin.create_set("Hidden", "practice", visible=None)
    admin.add_question(hidden, Q)
    closed = admin.create_set("Closed", "practice", end_at=t(minutes=-1))
    admin.add_question(closed, Q)
    p = person()
    home = p.get("/").text
    assert "Hidden" not in home
    assert not p.api(hidden, Q, "start")["ok"]
    j = p.api(closed, Q, "start")
    assert not j["ok"] and j["error"] == "開放時間已結束"


def test_one_environment_at_a_time(admin, person):
    """每人同時只開 1 題：開新題時舊題暫停，舊終端機收到暫停訊息"""
    sid = admin.create_set("Switch", "practice")
    admin.add_question(sid, Q)
    admin.add_question(sid, Q2)
    p = person()
    assert p.api(sid, Q, "start")["ok"]
    term = p.terminal(sid, Q)
    term.read(until="$ ")
    assert p.api(sid, Q2, "start")["ok"]
    out = term.read(timeout=10)
    assert '"paused"' in out and "本題環境已暫停" in out
    term.close()
    rows = [r for r in admin.get("/admin/instances").text.split("<tr>") if p.code in r]
    assert len(rows) == 2 and sum("running" in r for r in rows) == 1      # 兩個環境，只有一個在跑


def test_terminal_recording_replay_and_cleanup(admin, person):
    """終端機紀錄：每次連線一個 asciicast 檔、後台重播與文字檢視、刪題組／刪帳號時一併刪除"""
    import json
    sid = admin.create_set("Recording", "practice", block_paste="on")
    admin.add_question(sid, Q)
    p = person()
    aid = admin.account_id(p.username)
    assert p.api(sid, Q, "start")["ok"]
    term = p.terminal(sid, Q)
    term.read(until="$ ")
    for line in ("ls -l /srv\r", "echo 這是測試\r"):            # 一個字一個字打（一次送很多字會被當成貼上）
        for ch in line:
            term.send(ch)
        term.read(until="$ ")
    term.send("cat /etc/passwd | grep root")                   # 一次送很多字 → 視為貼上，被擋
    term.read(timeout=2)
    term.close()
    time.sleep(0.5)

    page = admin.get(f"/admin/participant/{aid}").text
    names = re.findall(rf'/admin/recording/{aid}/(s{sid}-{Q}-[0-9-]+\.cast)', page)
    assert len(names) == 1 and "Recording" in page and "未檢查" in page
    name = names[0]

    time.sleep(1.1)                                             # 同一題再連一次＋檢查 → 同一組裡兩筆
    p.check(sid, Q)
    term = p.terminal(sid, Q)
    term.read(until="$ ")
    term.close()
    time.sleep(0.5)
    page = admin.get(f"/admin/participant/{aid}").text
    assert len(re.findall(rf'/admin/recording/{aid}/s{sid}-{Q}-', page)) == 2
    assert "2 次" in page and "0/10" in page and "檢查 1 次" in page

    cast = admin.get(f"/admin/shell_log/{aid}/{name}?view=cast")
    assert cast.status_code == 200 and "attachment" in cast.headers["content-disposition"]
    lines = cast.text.splitlines()
    header = json.loads(lines[0])
    assert header["version"] == 2 and header["width"] == 120 and header["height"] == 30
    events = [json.loads(x) for x in lines[1:]]
    kinds = {e[1] for e in events}
    assert {"o", "i", "m"} <= kinds
    assert all(events[i][0] <= events[i + 1][0] for i in range(len(events) - 1))
    assert "echo 這是測試\r" in "".join(e[2] for e in events if e[1] == "i")

    inp = admin.get(f"/admin/shell_log/{aid}/{name}?view=input").text
    assert "ls -l /srv ⏎" in inp and "echo 這是測試 ⏎" in inp and "PASTE BLOCKED: cat /etc/passwd" in inp
    assert "MOCK" in admin.get(f"/admin/shell_log/{aid}/{name}?view=output").text
    player = [json.loads(x) for x in admin.get(f"/admin/shell_log/{aid}/{name}?view=player").text.splitlines()[1:]]
    assert [e[2] for e in player if e[1] == "m"][:2] == ["ls -l /srv ⏎", "echo 這是測試 ⏎"]

    rp = admin.get(f"/admin/recording/{aid}/{name}")
    assert rp.status_code == 200 and "asciinema-player.min.js" in rp.text and "ls -l /srv" in rp.text
    assert admin.get("/static/vendor/asciinema-player.min.js").status_code == 200
    # 不合法的檔名
    assert admin.get(f"/admin/shell_log/{aid}/..%2F..%2Flsa.db").status_code == 404
    assert admin.get(f"/admin/shell_log/{aid}/x.log").status_code == 404

    admin.delete_set(sid, "Recording")                          # 刪題組 → 紀錄一起刪
    assert f"/admin/recording/{aid}/" not in admin.get(f"/admin/participant/{aid}").text
    assert admin.get(f"/admin/shell_log/{aid}/{name}?view=cast").status_code == 404

    sid2 = admin.create_set("Recording 2", "practice")          # 刪帳號 → 紀錄一起刪
    admin.add_question(sid2, Q)
    assert p.api(sid2, Q, "start")["ok"]
    term = p.terminal(sid2, Q)
    term.read(until="$ ")
    term.close()
    time.sleep(0.5)
    name2 = re.findall(rf'/admin/recording/{aid}/([^"]+\.cast)', admin.get(f"/admin/participant/{aid}").text)[0]
    admin.delete_set(sid2, "Recording 2")
    sid3 = admin.create_set("Recording 3", "practice")
    admin.add_question(sid3, Q)
    assert p.api(sid3, Q, "start")["ok"]
    term = p.terminal(sid3, Q)
    term.read(until="$ ")
    term.close()
    time.sleep(0.5)
    name3 = re.findall(rf'/admin/recording/{aid}/([^"]+\.cast)', admin.get(f"/admin/participant/{aid}").text)[0]
    assert name3 != name2
    admin.post(f"/admin/sets/{sid3}/destroy_instances", data={"confirm": "DELETE"})
    r = admin.post(f"/admin/accounts/{aid}/delete")
    assert r.status_code == 303
    assert admin.get(f"/admin/shell_log/{aid}/{name3}?view=cast").status_code == 404


# ---------------- 測驗 ----------------
def test_assessment_locks_practice_and_final_check(admin, person):
    prac = admin.create_set("Practice B", "practice")
    admin.add_question(prac, Q)
    asm = admin.create_set("Assessment X", "assessment", start_at=t(minutes=-5), end_at=t(minutes=30),
                           score_policy="final", show_detail=None)
    admin.add_question(asm, Q)
    p = person()
    try:
        assert p.get("/", allow_redirects=False).headers["location"] == f"/s/{asm}"     # 首頁直接進測驗
        j = p.api(prac, Q, "start")
        assert not j["ok"] and "測驗進行中" in j["error"]
        term = p.terminal(prac, Q)
        assert "測驗進行中" in term.read(timeout=5)
        term.close()

        assert p.api(asm, Q, "start")["ok"]
        term = p.terminal(asm, Q)
        term.read(until="$ ")
        term.send("mock-pass\r")
        term.read(until="$ ")
        term.close()
        r = p.check(asm, Q)
        assert r["score"] == 10
        assert "items" not in r or not r["items"]                                     # 關閉檢查細項
        assert "尚未結束" in flash(admin.post(f"/admin/sets/{asm}/final"))

        # 結束測驗 → 練習恢復；最終校驗以結束時的狀態計分
        admin.save_set(asm, name="Assessment X", mode="assessment", start_at=t(hours=-1), end_at=t(minutes=-1),
                       score_policy="final", show_detail=None)
        assert p.api(prac, Q, "start")["ok"]
        r = admin.post(f"/admin/sets/{asm}/final")
        assert "最終校驗" in flash(r)
        for _ in range(30):
            time.sleep(1)
            if _scores(admin, asm)[p.code][-1] == "10":
                break
        assert _scores(admin, asm)[p.code][-1] == "10"
    finally:
        admin.save_set(asm, name="Assessment X", mode="assessment", start_at=t(hours=-2), end_at=t(hours=-1))


def test_assessment_requires_times(admin):
    sid = admin.create_set("No times", "practice")
    r = admin.save_set(sid, name="No times", mode="assessment")
    assert flash(r) == "已儲存（測驗題組需要設定開始與結束時間，作答者才能作答）"
    assert "未設定時間" in admin.get("/admin/sets").text


def test_timed_question_attempts(admin, person):
    sid = admin.create_set("Timed", "practice")
    admin.add_question(sid, Q, time_limit_min=10, max_attempts=1)
    admin.add_question(sid, Q2)
    p = person()
    j = p.api(sid, Q, "start")
    assert not j["ok"] and j["error"].startswith("本題限時")              # 要按「開始作答」
    j = p.api(sid, Q, "start", params={"begin": "1"})
    assert j["ok"] and j["timing"]["active"] and 0 < j["timing"]["seconds_left"] <= 600
    assert p.api(sid, Q2, "start")["ok"]                                  # 改開別題 → 限時作答中斷
    time.sleep(1)
    j = p.api(sid, Q, "start", params={"begin": "1"})
    assert not j["ok"] and "已用完作答次數" in j["error"]


# ---------------- 出席 ----------------
def test_attendance_and_summary(admin, person):
    sid = admin.create_set("Week 1", "practice", start_at=t(minutes=-30), end_at=t(minutes=30))
    admin.add_question(sid, Q)
    present = person()
    person()                                                              # 沒有任何動作 → 缺席
    present.get(f"/s/{sid}")
    assert present.api(sid, Q, "start")["ok"]
    rows = list(csv.reader(io.StringIO(admin.get(f"/admin/summary.csv?sets={sid}").text.lstrip("﻿"))))
    marks = [r for r in rows[1:] if r[0].startswith("C")]
    assert any("出席" in r for r in marks) and any("缺" in r for r in marks)


# ---------------- 語言 ----------------
def test_language_switch_and_english_participant_pages(server, admin, person):
    sid = admin.create_set("English", "practice")
    admin.add_question(sid, Q)
    p = person()
    r = p.get(f"/lang/en?next=/s/{sid}", allow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/s/{sid}" and "lang=en" in r.headers["set-cookie"]
    assert p.api(sid, Q, "start")["ok"]
    for path in ["/", f"/s/{sid}", f"/s/{sid}/q/{Q}", f"/s/{sid}/q/{Q}/term"]:
        text = visible_text(p.get(path).text)
        assert not CJK.findall(text), (path, sorted(set(re.findall(r"\S*[一-鿿]+\S*", text)))[:10])
    assert "Check complete" in p.check(sid, Q)["message"]
    p.get("/lang/zh-TW?next=/")


# ---------------- 題庫 ----------------
def test_question_status_and_export(admin):
    j = admin.get(f"/admin/questions/{Q}/status.json").json()
    assert j["template"]["status"] == "ready" and j["selftest"]["ok"]
    r = admin.get(f"/admin/questions/{Q}/export.zip")
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_tags_edit_filter_and_bulk(admin):
    """網頁改標籤會寫回 question.yaml（匯出 zip 帶著）；題組頁可以勾選批次納入／移出"""
    import zipfile
    page = admin.get("/admin/questions").text
    assert 'data-tag="systemd"' in page and 'class="qf-search"' in page      # 範例題本身的標籤

    r = admin.post(f"/admin/questions/{Q2}/tags", data={"tags": "network, 入門, Network"})
    assert r.status_code == 303 and f"#q-{Q2}" in r.headers["location"]
    assert "標籤已更新" in flash(r)
    page = admin.get("/admin/questions").text
    assert 'data-tag="入門"' in page and page.count('class="qf-tag" data-tag="network"') == 1
    z = zipfile.ZipFile(io.BytesIO(admin.get(f"/admin/questions/{Q2}/export.zip").content))
    yml = next(n for n in z.namelist() if n.endswith("question.yaml"))
    text = z.read(yml).decode()
    assert 'tags: ["network", "入門"]' in text and "# " in text                 # 註解還在
    assert admin.get(f"/admin/questions/{Q2}/status.json").json()["template"]["status"] == "ready"   # 不需要重建

    # 題目類型：顯示中文名稱、排在篩選列最前面，一般標籤裡不重複；英文介面顯示英文
    admin.post(f"/admin/questions/{Q2}/tags", data={"tags": "network, Setup, query"})
    typed = admin.create_set("Typed", "practice")
    for path in ("/admin/questions", f"/admin/sets/{typed}"):
        page = admin.get(path).text
        row = re.search(rf'data-q="{Q2}".*?(?=data-q="|\Z)', page, re.S).group(0)
        assert re.findall(r'class="qtag qtype qtype-(\w+)" data-tag="\w+">([^<]+)<', row) == [("setup", "設定題"), ("query", "查詢題")]
        assert re.findall(r'class="qtag" data-tag="(\w+)"', row) == ["network"]
        assert re.findall(r'class="qf-tag[^"]*" data-tag="(\w+)"', page)[:3] == ["troubleshooting", "setup", "query"]
    assert ">Setup</a>" in admin.get(f"/admin/sets/{typed}", cookies={"lang": "en"}).text
    admin.delete_set(typed, "Typed")

    r = admin.post(f"/admin/questions/{Q2}/tags", data={"tags": "a, " + "z" * 31})
    assert "標籤未儲存" in flash(r)

    sid = admin.create_set("Bulk", "practice")
    r = admin.post(f"/admin/sets/{sid}/bulk", data={"action": "include", "qid": [Q, Q2]})
    assert "已納入 2 題" in flash(r)
    page = admin.get(f"/admin/sets/{sid}").text
    assert page.count('data-in="1"') == 2 and 'name="qid"' in page
    admin.add_question(sid, Q, time_limit_min=15)              # 單題設定
    r = admin.post(f"/admin/sets/{sid}/bulk", data={"action": "exclude", "qid": [Q]})
    assert "已移出 1 題" in flash(r)
    page = admin.get(f"/admin/sets/{sid}").text
    assert page.count('data-in="1"') == 1
    admin.post(f"/admin/sets/{sid}/bulk", data={"action": "include", "qid": [Q]})
    assert f'name="time_{Q}" min="0" value="15"' in admin.get(f"/admin/sets/{sid}").text   # 設定保留
    assert "請先勾選題目" in flash(admin.post(f"/admin/sets/{sid}/bulk", data={"action": "include"}))
    admin.post(f"/admin/questions/{Q2}/tags", data={"tags": ""})
    admin.delete_set(sid, "Bulk")


def test_set_page_progress_and_single_save(admin):
    """題組頁：上方進度清單反映狀態；題目表整張一次儲存（納入、排序、限時、次數、配分）"""
    sid = admin.create_set("Steps", "assessment", visible=None)
    page = admin.get(f"/admin/sets/{sid}").text
    assert "測驗需要設定開始與結束時間" in page and "還沒有納入題目" in page and "還沒勾選「作答者可見」" in page
    assert 'id="questions-form"' in page and page.count(">儲存題目設定</button>") == 1

    data = {"qid": [Q, Q2], f"inc_{Q}": "on", f"sort_{Q}": "2", f"time_{Q}": "20", f"att_{Q}": "3",
            f"pts_{Q}_page": "4", f"pts_{Q}_boot": "2", f"pts_{Q}_restart": "2",
            f"sort_{Q2}": "1", f"time_{Q2}": "0", f"att_{Q2}": "0"}
    r = admin.post(f"/admin/sets/{sid}/questions", data=data)
    assert "納入 1 題" in flash(r) and r.headers["location"].endswith("#questions")
    page = admin.get(f"/admin/sets/{sid}").text
    assert "已納入 1 題，共 8 分" in page
    assert f'name="time_{Q}" min="0" value="20"' in page and f'name="att_{Q}" min="0" value="3"' in page
    assert f'name="pts_{Q}_page" value="4"' in page
    assert f'tr data-q="{Q2}" data-in="0"' in page

    admin.save_set(sid, name="Steps", mode="assessment", start_at=t(minutes=60), end_at=t(minutes=120))
    page = admin.get(f"/admin/sets/{sid}").text
    assert "測驗需要設定開始與結束時間" not in page and "已建立 0 / " in page
    admin.delete_set(sid, "Steps")


def test_upload_bad_zip(admin):
    r = admin.post("/admin/questions/upload", files={"file": ("x.zip", b"not a zip", "application/zip")})
    assert "上傳失敗" in flash(r)


def test_partial_selftest_shown(admin, tmp_path_factory):
    """terminal: console 題目初始 SSH 不通：自我測試只驗證未修正 0 分，後台顯示「部分通過」"""
    import json
    import sqlite3
    db = next(tmp_path_factory.getbasetemp().glob("lsa-server*/data/lsa.db"))
    result = {"at": "2026-11-25T00:00:00", "broken_score": 0.0, "total": 10.0, "broken_items": [],
              "broken_status": "unreachable", "partial": True, "ok": True,
              "note": "初始狀態 SSH 不通，無法自動套用 solution.yml；請用主控台手動驗證解答"}
    con = sqlite3.connect(db)
    old = con.execute("SELECT selftest_json FROM templates WHERE qid=?", (Q2,)).fetchone()[0]
    con.execute("UPDATE templates SET selftest_json=? WHERE qid=?", (json.dumps(result, ensure_ascii=False), Q2))
    con.commit()
    try:
        assert "部分通過" in admin.get("/admin/questions").text
        page = admin.get(f"/admin/questions/{Q2}").text
        assert "部分通過" in page and "手動驗證" in page
    finally:
        con.execute("UPDATE templates SET selftest_json=? WHERE qid=?", (old, Q2))
        con.commit()
        con.close()


def test_multi_node_group_flow(admin, person):
    """多節點題（mock）：建置、整組開啟、每台一個終端機分頁、檢查、重置"""
    qk = QK
    sid = admin.create_set("Group set", "practice")
    admin.add_question(sid, qk)
    p = person()
    assert p.api(sid, qk, "start")["ok"]
    page = p.get(f"/s/{sid}/q/{qk}").text
    assert '"name": "cp1"' in page and '"name": "w2"' in page          # 分頁

    rows = admin.get("/admin/instances").text
    assert all(n in rows for n in ("cp1", "w1", "w2"))

    for bad in ("nope", None):                                        # 不存在的節點、沒指定節點
        t = p.terminal(sid, qk, node=bad)
        assert "這台機器不提供終端機" in t.read(until="終端機")
        t.close()
    w1 = p.terminal(sid, qk, node="w1")
    assert "MOCK" in w1.read(until="$ ")
    cp1 = p.terminal(sid, qk, node="cp1")                             # 兩台同時連著
    assert "MOCK" in cp1.read(until="$ ")
    assert p.check(sid, qk)["score"] == 0
    cp1.send("mock-pass\r")
    cp1.read(until="$ ")
    assert p.check(sid, qk)["score"] == 10
    w1.close()
    cp1.close()

    aid = admin.account_id(p.username)
    html = admin.get(f"/admin/participant/{aid}").text
    assert ">w1<" in html and ">cp1<" in html                         # 紀錄依節點標示

    assert p.api(sid, qk, "reset")["ok"]
    assert "cp1" not in admin.get("/admin/instances").text
    assert p.api(sid, qk, "start")["ok"]
    assert admin.get("/admin/instances").text.count("cp1") == 1
    admin.delete_set(sid, "Group set")


def test_multi_node_grader_and_admin_actions(admin, person):
    """example-net（mock）：grader 沒有分頁、按檢查會開關 grader；後台對整組的操作；預先建立以機器數計"""
    sid = admin.create_set("Net set", "practice")
    admin.add_question(sid, QN)
    p = person()
    assert p.api(sid, QN, "start")["ok"]
    page = p.get(f"/s/{sid}/q/{QN}").text
    assert '"name": "pc1"' in page and '"name": "grader"' not in page   # grader 沒有分頁
    t = p.terminal(sid, QN, node="grader")
    assert "這台機器不提供終端機" in t.read(until="終端機")
    t.close()
    t = p.terminal(sid, QN, node="pc1")
    t.read(until="$ ")
    assert p.check(sid, QN)["score"] == 0                                # 檢查流程（含開關 grader）沒出錯
    t.send("mock-pass\r")
    t.read(until="$ ")
    t.close()
    assert p.check(sid, QN)["score"] == 10

    row = next(r for r in re.findall(r"<tr>(.*?)</tr>", admin.get("/admin/instances").text, re.S) if "Net set" in r)
    assert all(f">{n}<" in row for n in ("pc1", "r1", "web", "grader"))
    iid = re.search(r'/admin/instances/(\d+)/stop"', row).group(1)
    for action in ("stop", "start"):                                      # 後台停止／啟動整組
        r = admin.post(f"/admin/instances/{iid}/{action}")
        assert r.status_code == 303 and "完成" in flash(r), flash(r)
    assert f'/admin/instances/{iid}/stop"' in admin.get("/admin/instances").text
    r = admin.post(f"/admin/instances/{iid}/destroy")
    assert "完成" in flash(r) and f"/admin/instances/{iid}/" not in admin.get("/admin/instances").text

    # 預先建立以機器數計：同樣的帳號，多節點題（4 台）要算單機題的 4 倍；超過上限會被擋
    settings = {"site_title": "Linux 實作能力檢驗系統", "notice": "", "max_running": "1", "idle_stop_min": "30",
                "code_pattern": "^[A-Za-z0-9]{4,20}$", "default_lang": "zh-TW"}
    single = admin.create_set("Single ref", "practice")
    admin.add_question(single, Q)
    admin.post("/admin/settings", data=dict(settings, max_instances="1"))

    def wanted(set_id):
        m = re.search(r"達到 (\d+).*目前 (\d+)", flash(admin.post(f"/admin/sets/{set_id}/prewarm", data={})))
        assert m, "prewarm was not blocked by the limit"
        return int(m.group(1)) - int(m.group(2))
    k = wanted(single)
    assert k > 0 and wanted(sid) == 4 * k
    admin.post("/admin/settings", data=dict(settings, max_instances="1000"))
    admin.post(f"/admin/sets/{single}/delete", data={"confirm": "Single ref"})
    r = admin.post(f"/admin/sets/{sid}/prewarm", data={})
    assert f"開始預先建立 {4 * k} 個實例" in flash(r), flash(r)
    for _ in range(100):
        if admin.get("/admin/instances").text.count(">grader<") >= k:
            break
        time.sleep(0.5)
    else:
        raise AssertionError("prewarm did not finish")
    admin.delete_set(sid, "Net set")


def test_multi_node_rebuild_and_delete(admin):
    """多節點題重新建置會換掉每個節點的範本；刪除題目會刪掉全部節點範本"""
    import zipfile
    buf = io.BytesIO()
    src = Path(__file__).resolve().parents[2] / "questions" / QN
    with zipfile.ZipFile(buf, "w") as zf:
        for f in src.rglob("*"):
            if f.is_file():
                zf.write(f, f"net-copy/{f.relative_to(src)}")
    r = admin.post("/admin/questions/upload", files={"file": ("net-copy.zip", buf.getvalue(), "application/zip")})
    assert "上傳失敗" not in flash(r), flash(r)
    j1 = admin.build("net-copy", timeout=60)
    j2 = admin.build("net-copy", timeout=60)                             # 重建
    assert j1["selftest"]["ok"] and j2["selftest"]["ok"]
    assert j2["template"]["vmid"] != j1["template"]["vmid"]
    r = admin.post("/admin/questions/net-copy/delete")
    assert "已刪除" in flash(r), flash(r)
    assert admin.get("/admin/questions/net-copy/status.json").json()["template"] is None
