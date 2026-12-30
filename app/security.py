import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
import string
import time
from collections import OrderedDict

log = logging.getLogger("security")


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${h.hex()}"


def parse_networks(text: str) -> list:
    """「10.0.0.0/8, 192.168.1.5」-> 網段清單；格式錯誤丟 ValueError"""
    return [ipaddress.ip_network(x, strict=False) for x in re.split(r"[\s,;，、]+", text or "") if x]


def ip_allowed(ip: str | None, text: str) -> bool:
    """來源 IP 是否在允許清單內；清單空白 = 不限制"""
    nets = parse_networks(text)
    if not nets:
        return True
    try:
        addr = ipaddress.ip_address(ip or "")
    except ValueError:
        return False
    addr = getattr(addr, "ipv4_mapped", None) or addr
    return any(addr in n for n in nets)


class LoginLimiter:
    """登入失敗次數限制：同一個來源 IP 對同一個帳號，window 秒內失敗 limit 次就暫停登入，直到最早的失敗過期。

    只看「IP＋帳號」的組合：不鎖整個帳號（否則別人亂試就能讓作答者登不進來），也不鎖整個 IP（教室可能共用
    一個對外 IP）。只存在記憶體，重啟網站會清除。"""

    def __init__(self, limit: int = 10, window: int = 300, max_keys: int = 10_000, clock=time.monotonic) -> None:
        self.limit, self.window, self.max_keys, self.clock = limit, window, max_keys, clock
        self._fails: OrderedDict[tuple[str, str], list[float]] = OrderedDict()

    @staticmethod
    def _key(user: str, ip: str | None) -> tuple[str, str]:
        return user.strip()[:100], ip or ""

    def wait(self, user: str, ip: str | None) -> int:
        """還要等幾秒才能再試；0 = 可以登入"""
        key, now = self._key(user, ip), self.clock()
        fails = [x for x in self._fails.get(key, ()) if now - x < self.window]
        if not fails:
            self._fails.pop(key, None)
            return 0
        self._fails[key] = fails
        return 0 if len(fails) < self.limit else max(1, int(self.window - (now - fails[0]) + 0.999))

    def failed(self, user: str, ip: str | None) -> None:
        key = self._key(user, ip)
        self._fails.setdefault(key, []).append(self.clock())
        self._fails.move_to_end(key)
        while len(self._fails) > self.max_keys:      # 用大量不存在的帳號亂試時，不讓記憶體一直長
            self._fails.popitem(last=False)
        if len(self._fails[key]) == self.limit:
            log.warning("login paused: user=%r ip=%s (%d failures)", key[0], key[1], self.limit)

    def clear(self, user: str, ip: str | None = None) -> None:
        """登入成功清除該來源；不給 ip = 清除這個帳號的全部來源（管理者重設密碼時）"""
        for key in [k for k in self._fails if k[0] == user.strip() and ip in (None, k[1])]:
            del self._fails[key]


participant_logins = LoginLimiter()
admin_logins = LoginLimiter()


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
    except ValueError:
        return False
    calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(calc.hex(), h)


def random_password(n: int = 8) -> str:
    # 去掉容易混淆的字元，方便作答者照紙條輸入
    alphabet = "".join(c for c in string.ascii_lowercase + string.digits if c not in "il1o0")
    return "".join(secrets.choice(alphabet) for _ in range(n))
