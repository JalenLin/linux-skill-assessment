"""題目分析：用手算得出答案的紀錄，逐項核對"""
import json
from datetime import datetime, timedelta

import pytest

from app import analysis, questions, recording, sets
from conftest import EXAMPLE

T0 = datetime(2026, 1, 5, 9, 0, 0)
ALL = {"page", "boot", "restart"}


def at(m):
    return (T0 + timedelta(minutes=m)).isoformat(timespec="seconds")


@pytest.fixture
def env(appdb):
    """a1、a2 滿分（10、30 分鐘）；a3 只過 page；a4 開題沒檢查；a5 只進題組；a6 測試帳號"""
    q = questions.load_one(EXAMPLE)
    sid = appdb.execute("INSERT INTO qsets(name,mode,visible) VALUES('ana','practice',1)")
    appdb.execute("INSERT INTO set_questions(set_id,qid) VALUES(?,?)", (sid, q.qid))
    ids = [appdb.execute("INSERT INTO accounts(username,password_hash,is_tester) VALUES(?,'x',?)", (f"ana{i}", int(i == 6)))
           for i in range(1, 7)]

    def act(a, kind, m):
        appdb.execute("INSERT INTO activity(account_id,set_id,kind,qid,at) VALUES(?,?,?,?,?)",
                      (a, sid, kind, q.qid if kind == "start" else None, at(m)))

    def run(a, passed, m, final=0):
        appdb.execute("INSERT INTO check_runs(account_id,set_id,qid,status,is_final,score,results_json,started_at) "
                      "VALUES(?,?,?,'done',?,0,?,?)",
                      (a, sid, q.qid, final, json.dumps([{"id": c.id, "passed": c.id in passed} for c in q.checks]), at(m)))
    a1, a2, a3, a4, a5, a6 = ids
    for a in ids:
        act(a, "view", 0)
    act(a1, "start", 0); run(a1, ALL, 10); run(a1, {"page"}, 12)
    act(a2, "start", 0); act(a2, "start", 25)                      # 再開一次：從第一次算起
    run(a2, set(), 5); run(a2, {"page"}, 20); run(a2, ALL, 30)
    act(a3, "start", 0); run(a3, {"page"}, 40)
    act(a4, "start", 0)
    act(a6, "start", 0); run(a6, ALL, 1)
    run(a5, set(), 90, final=1)                                    # 最終校驗不算「有做這題」
    yield sid, q, ids
    for t in ("activity", "check_runs"):
        appdb.execute(f"DELETE FROM {t} WHERE set_id=?", (sid,))
    for a in ids:
        recording.delete_account(a)
        appdb.execute("DELETE FROM accounts WHERE id=?", (a,))
    appdb.execute("DELETE FROM set_questions WHERE set_id=?", (sid,))
    appdb.execute("DELETE FROM qsets WHERE id=?", (sid,))


def test_report_figures(env):
    sid, _q, _ids = env
    rep = analysis.report(sets.get(sid))
    r = rep["rows"][0]
    assert (rep["n_people"], r["opened"], r["n_checked"], r["full"]) == (5, 4, 3, 2)
    assert r["avg"] == (10 + 10 + 6 + 0) / 4
    assert r["solve"] == {"n": 2, "median": 20.0, "min": 10.0, "max": 30.0}
    assert r["tries"] == 2                                         # 第 1 次、第 3 次的中位數
    assert {c["id"]: c["failed"] for c in r["checks"]} == {"page": 0, "boot": 1, "restart": 1}
    assert r["shell"] is None
    t = analysis.report(sets.get(sid), testers=True)
    assert (t["n_people"], t["rows"][0]["opened"], t["rows"][0]["solve"]["min"]) == (6, 5, 1.0)


def test_final_policy_before_final_grading(env, appdb):
    """計分方式是最終校驗：校驗前沒有分數，但解題時間照樣有"""
    sid, _q, _ids = env
    appdb.execute("UPDATE qsets SET score_policy='final' WHERE id=?", (sid,))
    r = analysis.report(sets.get(sid))["rows"][0]
    assert r["full"] is None and r["avg"] is None and r["solve"]["n"] == 2


def test_terminal_time_from_recordings(env):
    """重疊的連線只算一次；寫到一半的最後一行略過；檔尾一筆很大的輸出也讀得到"""
    sid, q, ids = env
    d = recording.account_dir(ids[0])
    d.mkdir(parents=True)

    def cast(n, start, *lines):
        (d / f"s{sid}-{q.qid}-20260105-09000{n}.cast").write_text(
            "\n".join([json.dumps({"version": 2, "timestamp": start}), *lines]))
    cast(1, 1000, '[1.0, "o", "a"]', '[600.0, "o", "b"]')
    cast(2, 1300, '[900.0, "o", "c"]', '[901.0, "o", "bro')        # 1000–1600 與 1300–2200 → 1200 秒
    cast(3, 5000, json.dumps([300.0, "o", "x" * 100000]))
    cast(4, 9000)                                                  # 沒有任何事件
    (d / f"s{sid + 1}-{q.qid}-20260105-090000.cast").write_text('{"timestamp": 1}\n[9999, "o", "x"]\n')   # 別的題組
    assert sorted(recording.spans(ids[0], sid)[q.qid]) == [(1000, 1600), (1300, 2200), (5000, 5300)]
    assert analysis.report(sets.get(sid))["rows"][0]["shell"]["median"] == 25.0


def test_hardest_first():
    row = lambda n, opened, full, avg: {"n": n, "opened": opened, "full": full, "avg": avg, "total": 10}
    rows = [row("easy", 4, 4, 10), row("none", 0, None, None), row("hard", 4, 1, 3), row("harder", 4, 1, 2)]
    assert [r["n"] for r in analysis.hardest_first(rows)] == ["harder", "hard", "easy", "none"]
