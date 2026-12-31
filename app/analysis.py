"""題目分析：從現有紀錄（activity、check_runs、終端機紀錄）統計每題的難度指標，只讀不寫。"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from statistics import median

from . import db, grader, recording, sets


def _union_seconds(spans: list[tuple[float, float]]) -> float:
    """多個連線時段的總長度，重疊的部分（多節點題同時開幾個終端機）只算一次"""
    total, end = 0.0, float("-inf")
    for a, b in sorted(spans):
        total += max(0.0, b - max(a, end))
        end = max(end, b)
    return total


def _stats(minutes: list[float]) -> dict | None:
    return {"n": len(minutes), "median": median(minutes), "min": min(minutes), "max": max(minutes)} if minutes else None


def report(st: dict, testers: bool = False) -> dict:
    """{n_people, rows}：每題一列。
    - 參加的人：開放時間內有活動，或開過任何一題的人；不含測試帳號（testers=True 時包含）
    - opened：開過環境或按過檢查；full、avg 的分母都是 opened（沒檢查的算 0 分）
    - solve：第一次開題到第一次檢查拿滿分的分鐘數，只有拿到滿分的人才有
    - checks：每項檢查「至今沒通過過」的人數，分母是檢查過的人（n_checked）"""
    sid = st["id"]
    qs = sets.questions_of(sid)
    accs = {r["id"] for r in db.query("SELECT id FROM accounts" + ("" if testers else " WHERE is_tester=0"))}
    scores, totals = grader.set_scores(st, qs)
    first: dict[tuple[int, str], str] = {}
    for r in db.query("SELECT account_id, qid, MIN(at) at FROM activity WHERE set_id=? AND kind='start' "
                      "GROUP BY account_id, qid", (sid,)):
        first[(r["account_id"], r["qid"])] = r["at"]
    runs: dict[tuple[int, str], list[dict]] = defaultdict(list)
    for r in db.query("SELECT account_id, qid, is_final, results_json, started_at FROM check_runs "
                      "WHERE set_id=? AND status='done' ORDER BY id", (sid,)):
        r["passed"] = {i["id"] for i in json.loads(r.pop("results_json") or "[]") if i["passed"]}
        runs[(r["account_id"], r["qid"])].append(r)
    opened = {k for k in first if k[0] in accs} | \
             {k for k, v in runs.items() if k[0] in accs and any(not r["is_final"] for r in v)}
    people = {a for a, _q in opened} | (set(sets.attendance(st)) & accs)
    term = {a: recording.spans(a, sid) for a in {a for a, _q in opened}}

    rows = []
    for q in qs:
        who = sorted(a for a, qid in opened if qid == q.qid)
        checks = sets.effective_checks(q, sid)
        need = {c.id for c in checks if c.points > 0}             # 0 分的項目不影響滿分
        solve, tries, shell = [], [], []
        for a in who:
            mine = [r for r in runs.get((a, q.qid), []) if not r["is_final"]]
            n = next((i for i, r in enumerate(mine) if need and need <= r["passed"]), None)
            if n is not None:
                tries.append(n + 1)
                if (a, q.qid) in first:
                    sec = (datetime.fromisoformat(mine[n]["started_at"])
                           - datetime.fromisoformat(first[(a, q.qid)])).total_seconds()
                    solve.append(max(0.0, sec / 60))
            if spans := term[a].get(q.qid):
                shell.append(_union_seconds(spans) / 60)
        checked = [a for a in who if runs.get((a, q.qid))]
        items = [{"desc": q.check_desc(c.id), "id": c.id, "failed": sum(
            1 for a in checked if not any(c.id in r["passed"] for r in runs[(a, q.qid)]))} for c in checks]
        got = [scores.get((a, q.qid)) for a in who]
        graded = any(g is not None for g in got)                  # 計分方式是最終校驗、還沒校驗時沒有分數
        total = totals[q.qid]
        rows.append({
            "q": q, "total": total, "opened": len(who), "n_checked": len(checked),
            "full": sum(1 for g in got if g is not None and total and g >= total) if graded else None,
            "avg": sum(g or 0 for g in got) / len(got) if graded else None,
            "solve": _stats(solve), "tries": median(tries) if tries else None, "shell": _stats(shell),
            "checks": items, "worst": max(items, key=lambda i: i["failed"], default=None)})
    return {"n_people": len(people), "rows": rows}


def hardest_first(rows: list[dict]) -> list[dict]:
    """滿分率低的在前；同樣時平均得分率低的在前；沒人做或還沒有分數的排最後"""
    def key(r):
        if not r["opened"] or r["full"] is None:
            return (1, 0, 0)
        return (0, r["full"] / r["opened"], r["avg"] / r["total"] if r["total"] else 0)
    return sorted(rows, key=key)
