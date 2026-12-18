"""SQLite 資料庫：個人支出。"""
import os
import sqlite3
from pathlib import Path

# 放在 data/ 資料夾：Docker 會把這個資料夾掛到主機上，容器刪掉資料也還在
DB_PATH = Path(os.getenv("DB_PATH") or Path(__file__).parent / "data" / "expenses.db")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row  # 查詢結果可以用欄位名稱取值，也能轉成 dict
    return conn


def init_db() -> None:
    """建立資料表（已存在就跳過）。"""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS expenses (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    TEXT NOT NULL,
                date       TEXT NOT NULL,          -- YYYY-MM-DD
                item       TEXT NOT NULL,
                category   TEXT NOT NULL,
                amount     REAL NOT NULL,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            )
        """)
        # ---------- 分帳 ----------
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (          -- 記住成員名稱（顯示用、私訊時辨識）
                user_id TEXT PRIMARY KEY,
                name    TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS splits (         -- 一筆分帳：誰付的、總額
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                creator_id  TEXT NOT NULL,              -- 誰建立的
                payer_id    TEXT NOT NULL,              -- 誰付的錢
                date        TEXT NOT NULL,
                item        TEXT NOT NULL,
                category    TEXT NOT NULL,
                total       REAL NOT NULL,
                expense_id  INTEGER,                    -- 建立者自己那份記到 expenses 的編號
                created_at  TEXT DEFAULT (datetime('now', 'localtime'))
            );
            CREATE TABLE IF NOT EXISTS split_shares (   -- 每個人分攤多少（含付款人自己）
                split_id INTEGER NOT NULL REFERENCES splits(id) ON DELETE CASCADE,
                user_id  TEXT NOT NULL,
                amount   REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settlements (    -- 還款：from 付錢給 to
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                from_id    TEXT NOT NULL,
                to_id      TEXT NOT NULL,
                amount     REAL NOT NULL,
                date       TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );
            CREATE TABLE IF NOT EXISTS aliases (        -- 別稱：每個人自己的叫法（我的「女友」= 某位成員）
                owner_id TEXT NOT NULL,                 -- 誰設定的
                alias    TEXT NOT NULL,                 -- 別稱，存小寫
                user_id  TEXT NOT NULL,                 -- 指的是誰
                PRIMARY KEY (owner_id, alias)
            );
        """)


def add_expense(user_id: str, date: str, item: str, category: str, amount: float) -> int:
    """新增一筆支出，回傳新編號。"""
    with connect() as conn:  # with 結束時自動 commit
        cur = conn.execute(
            "INSERT INTO expenses (user_id, date, item, category, amount) VALUES (?, ?, ?, ?, ?)",
            (user_id, date, item, category, amount),
        )
        assert cur.lastrowid is not None  # INSERT 成功一定有編號（給 Pylance 看）
        return cur.lastrowid


def get_expense(user_id: str, expense_id: int) -> dict | None:
    """取得某人的一筆支出（不是本人的查不到）。"""
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM expenses WHERE id = ? AND user_id = ?", (expense_id, user_id)
        ).fetchone()
    return dict(row) if row else None


EDITABLE = ("date", "item", "category", "amount")  # 只允許改這些欄位


def update_expense(user_id: str, expense_id: int, changes: dict) -> bool:
    """修改某人的一筆支出，有改到回傳 True。changes 例如 {"amount": 150}。"""
    changes = {k: v for k, v in changes.items() if k in EDITABLE}  # 欄位名稱會拼進 SQL，只放白名單
    if not changes:
        return False
    sets = ", ".join(f"{k} = ?" for k in changes)
    with connect() as conn:
        cur = conn.execute(
            f"UPDATE expenses SET {sets} WHERE id = ? AND user_id = ?",
            (*changes.values(), expense_id, user_id),
        )
        return cur.rowcount > 0


def delete_expense(user_id: str, expense_id: int) -> bool:
    """刪除某人的一筆支出，有刪到回傳 True。條件加 user_id，避免刪到別人的資料。"""
    with connect() as conn:
        cur = conn.execute("DELETE FROM expenses WHERE id = ? AND user_id = ?", (expense_id, user_id))
        return cur.rowcount > 0


def find_expenses(user_id: str, start_date: str, end_date: str,
                  category: str | None = None, keyword: str | None = None) -> list[dict]:
    """查詢某人在某段期間（含頭尾）的支出，可再用分類、品項關鍵字篩選。依日期排序。"""
    sql = "SELECT * FROM expenses WHERE user_id = ? AND date BETWEEN ? AND ?"
    params: list = [user_id, start_date, end_date]
    if category:
        sql += " AND category = ?"
        params.append(category)
    if keyword:
        sql += " AND item LIKE ?"          # LIKE '%午餐%' = 品項包含「午餐」
        params.append(f"%{keyword}%")
    with connect() as conn:
        rows = conn.execute(sql + " ORDER BY date, id", params).fetchall()
    return [dict(r) for r in rows]


# ---------- 成員 ----------

def remember_user(user_id: str, name: str) -> None:
    """記住（或更新）成員的顯示名稱。"""
    with connect() as conn:
        conn.execute(
            "INSERT INTO users (user_id, name) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET name = excluded.name",
            (user_id, name),
        )


def all_users() -> dict[str, str]:
    """所有記住的成員：user_id → 名稱。"""
    with connect() as conn:
        return {r["user_id"]: r["name"] for r in conn.execute("SELECT * FROM users")}


def set_alias(owner_id: str, alias: str, user_id: str) -> None:
    """設定（或覆蓋）別稱。"""
    with connect() as conn:
        conn.execute(
            "INSERT INTO aliases (owner_id, alias, user_id) VALUES (?, ?, ?) "
            "ON CONFLICT(owner_id, alias) DO UPDATE SET user_id = excluded.user_id",
            (owner_id, alias.lower(), user_id),
        )


def delete_alias(owner_id: str, alias: str) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM aliases WHERE owner_id = ? AND alias = ?", (owner_id, alias.lower()))
        return cur.rowcount > 0


def get_aliases(owner_id: str) -> dict[str, str]:
    """這個人設定的別稱：別稱 → user_id。"""
    with connect() as conn:
        rows = conn.execute("SELECT alias, user_id FROM aliases WHERE owner_id = ?", (owner_id,))
        return {r["alias"]: r["user_id"] for r in rows}


# ---------- 分帳 ----------

def add_split(creator_id: str, payer_id: str, date: str, item: str, category: str,
              total: float, shares: dict[str, float]) -> int:
    """建立分帳。建立者有分攤的話，他那份也記進個人支出。全部在同一個 transaction。"""
    with connect() as conn:
        expense_id = None
        if creator_id in shares:
            cur = conn.execute(
                "INSERT INTO expenses (user_id, date, item, category, amount) VALUES (?, ?, ?, ?, ?)",
                (creator_id, date, f"{item}（分帳）", category, shares[creator_id]),
            )
            expense_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO splits (creator_id, payer_id, date, item, category, total, expense_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (creator_id, payer_id, date, item, category, total, expense_id),
        )
        split_id = cur.lastrowid
        assert split_id is not None
        conn.executemany(
            "INSERT INTO split_shares (split_id, user_id, amount) VALUES (?, ?, ?)",
            [(split_id, uid, amt) for uid, amt in shares.items()],
        )
        return split_id


def get_split(split_id: int) -> dict | None:
    """一筆分帳，含 shares：{user_id: 金額}。"""
    with connect() as conn:
        row = conn.execute("SELECT * FROM splits WHERE id = ?", (split_id,)).fetchone()
        if not row:
            return None
        shares = conn.execute("SELECT user_id, amount FROM split_shares WHERE split_id = ?", (split_id,))
        return {**dict(row), "shares": {r["user_id"]: r["amount"] for r in shares}}


def recent_splits(user_id: str, other_id: str | None = None, limit: int = 10) -> list[dict]:
    """與 user 有關（付款或有分攤）的最近分帳；給 other_id 就只看兩人都有參與的。"""
    with connect() as conn:
        ids = [r["id"] for r in conn.execute(
            "SELECT DISTINCT s.id FROM splits s JOIN split_shares sh ON sh.split_id = s.id "
            "WHERE s.payer_id = ? OR sh.user_id = ? ORDER BY s.date DESC, s.id DESC",
            (user_id, user_id),
        )]
    splits = [s for s in (get_split(i) for i in ids) if s]
    if other_id:
        splits = [s for s in splits
                  if {user_id, other_id} <= {s["payer_id"], *s["shares"]}]
    return splits[:limit]


def delete_split(split_id: int) -> bool:
    """刪除分帳，連同分攤明細、建立者那筆個人支出。"""
    split = get_split(split_id)
    if not split:
        return False
    with connect() as conn:
        conn.execute("DELETE FROM split_shares WHERE split_id = ?", (split_id,))
        conn.execute("DELETE FROM splits WHERE id = ?", (split_id,))
        if split["expense_id"]:
            conn.execute("DELETE FROM expenses WHERE id = ?", (split["expense_id"],))
    return True


def add_settlement(from_id: str, to_id: str, amount: float, date: str) -> int:
    """記錄還款：from_id 付 amount 給 to_id。"""
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO settlements (from_id, to_id, amount, date) VALUES (?, ?, ?, ?)",
            (from_id, to_id, amount, date),
        )
        assert cur.lastrowid is not None
        return cur.lastrowid


def balances(user_id: str) -> dict[str, float]:
    """和每個人的淨額：正數 = 對方欠我，負數 = 我欠對方。雙方互欠會自動抵銷。"""
    net: dict[str, float] = {}
    with connect() as conn:
        # 我付的分帳：其他人的份 = 他們欠我
        for r in conn.execute(
            "SELECT sh.user_id, sh.amount FROM splits s JOIN split_shares sh ON sh.split_id = s.id "
            "WHERE s.payer_id = ? AND sh.user_id != ?", (user_id, user_id)):
            net[r["user_id"]] = net.get(r["user_id"], 0) + r["amount"]
        # 別人付的分帳：我的份 = 我欠付款人
        for r in conn.execute(
            "SELECT s.payer_id, sh.amount FROM splits s JOIN split_shares sh ON sh.split_id = s.id "
            "WHERE sh.user_id = ? AND s.payer_id != ?", (user_id, user_id)):
            net[r["payer_id"]] = net.get(r["payer_id"], 0) - r["amount"]
        # 還款：別人還我 → 他欠我的變少；我還別人 → 我欠他的變少
        for r in conn.execute("SELECT from_id, amount FROM settlements WHERE to_id = ?", (user_id,)):
            net[r["from_id"]] = net.get(r["from_id"], 0) - r["amount"]
        for r in conn.execute("SELECT to_id, amount FROM settlements WHERE from_id = ?", (user_id,)):
            net[r["to_id"]] = net.get(r["to_id"], 0) + r["amount"]
    return {uid: round(v, 2) for uid, v in net.items() if abs(v) >= 0.01}
