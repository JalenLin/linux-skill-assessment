"""回收帳號：清掉作答者留下的一切（編號、環境、檢查與作答紀錄、錄影、活動紀錄），讓帳號可以發給下一個人。

分兩段：
- lock()：立即生效的資料庫部分。解除編號、讓已登入的 session 失效、清掉紀錄，
  並暫時把密碼換成無法登入的值，避免環境還在重建時就有人登入接手舊環境。
- run()：背景工作。刪除舊環境、（可選）依原本的題組與題目重新預先建立，最後設定密碼、開放登入。
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from . import db, instances, questions, recording, sets
from .security import hash_password, random_password

log = logging.getLogger(__name__)
LOCKED = "!recycling"   # 不是合法的雜湊，verify_password 一定失敗


@dataclass
class Plan:
    account_id: int
    username: str
    old_hash: str
    instances: list[dict] = field(default_factory=list)
    slots: list[tuple[int, str]] = field(default_factory=list)   # 原本有環境的 (題組, 題目)


def busy(aids: list[int]) -> list[str]:
    """有檢查在排隊或進行中的帳號（這時候刪環境會讓檢查失敗）"""
    if not aids:
        return []
    marks = ",".join("?" * len(aids))
    return [r["username"] for r in db.query(
        f"SELECT DISTINCT a.username FROM check_runs c JOIN accounts a ON a.id=c.account_id "
        f"WHERE c.account_id IN ({marks}) AND c.status IN ('queued','running') ORDER BY a.username", tuple(aids))]


def lock(aids: list[int]) -> list[Plan]:
    plans = []
    for aid in aids:
        acc = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
        if acc is None:
            continue
        rows = db.query("SELECT * FROM instances WHERE account_id=? ORDER BY set_id, qid", (aid,))
        plans.append(Plan(aid, acc["username"],
                          acc["password_hash"] if acc["password_hash"] != LOCKED else "",
                          rows, [(r["set_id"], r["qid"]) for r in rows]))
        with db.tx() as conn:
            conn.execute("UPDATE accounts SET participant_code=NULL, bound_at=NULL, is_tester=0, password_hash=?, "
                         "session_gen=session_gen+1 WHERE id=?", (LOCKED, aid))
            for t in ("check_runs", "attempts", "activity"):
                conn.execute(f"DELETE FROM {t} WHERE account_id=?", (aid,))
        recording.delete_account(aid)
    return plans


async def run(plans: list[Plan], new_password: bool, reprepare: bool,
              progress: Callable[[str, int, int], None] = lambda *_a: None) -> dict:
    stats = {"destroyed": 0, "prepared": 0, "fail": 0}
    rows = [r for p in plans for r in p.instances]
    for i, r in enumerate(rows, 1):
        progress("destroy", i, len(rows))
        try:
            await instances.destroy(r)
            stats["destroyed"] += 1
        except Exception:  # noqa: BLE001
            log.exception("recycle: destroy instance %s", r["id"])
            stats["fail"] += 1

    if reprepare:
        by_q: dict[tuple[int, str], list[int]] = {}
        for p in plans:
            for slot in p.slots:
                by_q.setdefault(slot, []).append(p.account_id)
        todo = sum(len(v) for v in by_q.values())
        done = 0

        async def per_question(sid: int, qid: str, aids: list[int]):   # 同一題依序 clone，各題之間平行（同預先建立）
            nonlocal done
            q = questions.get(qid)
            if q is None or sets.get(sid) is None or not instances.template_for(qid):
                done += len(aids)
                return
            for aid in aids:
                acc = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
                try:
                    if await instances.prepare(acc, sid, q):
                        stats["prepared"] += 1
                except Exception:  # noqa: BLE001
                    log.exception("recycle: prepare %s %s %s", aid, sid, qid)
                    stats["fail"] += 1
                done += 1
                progress("prepare", done, todo)

        await asyncio.gather(*(per_question(sid, qid, aids) for (sid, qid), aids in by_q.items()))

    for p in plans:
        if new_password or not p.old_hash:
            pw = random_password()
            db.execute("UPDATE accounts SET password_hash=?, init_password=? WHERE id=?",
                       (hash_password(pw), pw, p.account_id))
        else:
            db.execute("UPDATE accounts SET password_hash=? WHERE id=?", (p.old_hash, p.account_id))
    return stats
