"""工具清單（給模型看）＋ 實際執行工具（呼叫 db）。"""
from dataclasses import dataclass, field
from datetime import date

import db

CATEGORIES = ["餐飲", "交通", "購物", "娛樂", "居住", "醫療", "教育", "其他"]

# 每個工具寫成一個 JSON schema，包含名稱、說明和參數
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "add_expense",
            "description": "記錄一筆支出",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "日期，格式 YYYY-MM-DD"},
                    "item": {"type": "string", "description": "品項，例如 午餐、捷運"},
                    "category": {"type": "string", "enum": CATEGORIES},
                    "amount": {"type": "number", "description": "金額"},
                },
                "required": ["date", "item", "category", "amount"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_expenses",
            "description": "查詢支出：總額、分類統計與明細。可用分類或品項關鍵字篩選，例如「這個月餐飲花多少」「午餐花多少」",
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "description": "開始日期 YYYY-MM-DD（沒講期間就不填，預設本月）"},
                    "end_date": {"type": "string", "description": "結束日期 YYYY-MM-DD"},
                    "category": {"type": "string", "enum": CATEGORIES, "description": "只看某個分類"},
                    "keyword": {"type": "string", "description": "品項關鍵字，例如 午餐、捷運"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_expense",
            "description": "依編號刪除一筆支出。不知道編號時，先用 query_expenses 找出 #編號",
            "parameters": {
                "type": "object",
                "properties": {
                    "expense_id": {"type": "integer", "description": "支出編號，例如 #12 就填 12"},
                },
                "required": ["expense_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_expense",
            "description": "依編號修改一筆支出，只填要改的欄位。不知道編號時，先用 query_expenses 找出 #編號",
            "parameters": {
                "type": "object",
                "properties": {
                    "expense_id": {"type": "integer", "description": "支出編號，例如 #12 就填 12"},
                    "date": {"type": "string", "description": "新日期 YYYY-MM-DD"},
                    "item": {"type": "string", "description": "新品項"},
                    "category": {"type": "string", "enum": CATEGORIES},
                    "amount": {"type": "number", "description": "新金額"},
                },
                "required": ["expense_id"],
            },
        },
    },
]


@dataclass
class Pending:
    """等使用者按按鈕確認才執行的動作。

    action：delete / update（個人支出），split / settle / delete_split（分帳，見 splits.py）
    target_id：要動的那筆編號（支出 #、分帳 S）；建立分帳時是 0
    data：動作需要的內容，例如 update 的 {"amount": 150}
    confirmer：誰可以按「確認」；空字串 = 發起人自己（還款要由收款人確認）
    """
    action: str
    target_id: int = 0
    data: dict = field(default_factory=dict)
    confirmer: str = ""


# ---------- 參數檢查：不信任模型，Python 再檢查一次 ----------

class ParamError(ValueError):
    """參數有問題，訊息會交回給模型（模型可能自己修正，或轉告使用者）。"""


class AskUser(ParamError):
    """一定要使用者回答才能繼續（例如有兩位同名成員）：程式直接問使用者，不經過模型轉述。"""


ASK = "❓"  # 工具結果以這個開頭 → llm.py 直接把問題回覆給使用者


def check_date(value, field="日期") -> str:
    try:
        d = date.fromisoformat(str(value))
    except ValueError:
        raise ParamError(f"{field}「{value}」看不懂，請用 YYYY-MM-DD")
    if d > date.today():
        raise ParamError(f"{field} {d} 在未來，請確認日期")
    return d.isoformat()


def check_amount(value) -> float:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise ParamError(f"金額「{value}」不是數字，請再說一次多少錢")
    if amount <= 0:
        raise ParamError("金額要大於 0")
    return amount


def check_category(value) -> str:
    if value not in CATEGORIES:
        raise ParamError(f"分類「{value}」不存在，可用：{'、'.join(CATEGORIES)}")
    return value


def check_item(value) -> str:
    item = str(value or "").strip()
    if not item:
        raise ParamError("請說是買了什麼")
    return item


def check_id(value) -> int:
    try:
        return int(str(value).lstrip("#"))  # 模型有時會填 "#12"
    except ValueError:
        raise ParamError(f"編號「{value}」看不懂，請用 #數字")


def fmt_row(r: dict) -> str:
    return f"#{r['id']} {r['date']} {r['item']}（{r['category']}）{r['amount']:g} 元"


# ---------- 執行工具 ----------

def describe(p: Pending, user_id: str) -> str:
    """確認訊息裡的一行，例如「修改 #3 午餐：金額 100 → 150」。"""
    row = db.get_expense(user_id, p.target_id)
    if row is None:
        return f"#{p.target_id}（已不存在）"
    if p.action == "delete":
        return f"刪除 {fmt_row(row)}"
    names = {"date": "日期", "item": "品項", "category": "分類", "amount": "金額"}
    diff = "、".join(f"{names[k]} {row[k]:g} → {v:g}" if k == "amount" else f"{names[k]} {row[k]} → {v}"
                    for k, v in p.data.items())
    return f"修改 #{row['id']} {row['item']}：{diff}"


def apply(p: Pending, user_id: str) -> str:
    """使用者按「確認」後才呼叫：真正寫入資料庫。"""
    row = db.get_expense(user_id, p.target_id)
    if row is None:
        return f"⚠️ #{p.target_id} 已不存在"
    if p.action == "delete":
        db.delete_expense(user_id, p.target_id)
        return f"🗑️ 已刪除 {fmt_row(row)}"
    db.update_expense(user_id, p.target_id, p.data)
    new_row = db.get_expense(user_id, p.target_id)
    assert new_row is not None
    return f"✏️ 已修改 {fmt_row(new_row)}"


def fmt_query(rows: list[dict], title: str) -> str:
    """查詢結果：總額 → 分類統計（佔比）→ 明細。"""
    total = sum(r["amount"] for r in rows)
    by_cat: dict[str, float] = {}
    for r in rows:
        by_cat[r["category"]] = by_cat.get(r["category"], 0) + r["amount"]
    stats = "、".join(f"{c} {a:g} 元（{a / total:.0%}）"
                      for c, a in sorted(by_cat.items(), key=lambda x: -x[1]))
    lines = "\n".join(fmt_row(r) for r in rows)
    return f"{title} 共 {len(rows)} 筆，{total:g} 元\n分類：{stats}\n明細：\n{lines}"


def run(name: str, args: dict, user_id: str) -> tuple[str, Pending | None]:
    """檢查參數後執行工具。回傳（給模型看的結果文字, 待確認動作）。
    新增／查詢：直接執行，待確認動作是 None。
    修改／刪除：「不執行」，回傳 Pending，等使用者在 Discord 按確認後才由 apply() 寫入。"""
    try:
        if name == "add_expense":
            d = check_date(args.get("date"))
            item = check_item(args.get("item"))
            category = check_category(args.get("category"))
            amount = check_amount(args.get("amount"))
            new_id = db.add_expense(user_id, d, item, category, amount)
            return f"已記錄 #{new_id}：{d} {item}（{category}）{amount:g} 元", None

        if name == "query_expenses":
            today = date.today()
            # 沒講期間 → 預設本月；只講開始 → 查到今天
            start = check_date(args.get("start_date") or today.replace(day=1).isoformat(), "開始日期")
            # 結束日期可以是未來（例如「這個月」查到月底），所以只檢查格式
            end = args.get("end_date") or today.isoformat()
            try:
                end = date.fromisoformat(str(end)).isoformat()
            except ValueError:
                raise ParamError(f"結束日期「{end}」看不懂，請用 YYYY-MM-DD")
            if start > end:
                raise ParamError(f"開始日期 {start} 晚於結束日期 {end}")
            category = check_category(args["category"]) if args.get("category") else None
            keyword = str(args.get("keyword") or "").strip() or None

            rows = db.find_expenses(user_id, start, end, category, keyword)  # 已依日期排序
            title = f"{start} ~ {end}" + "".join(f"「{x}」" for x in (category, keyword) if x)
            if not rows:
                return f"{title} 沒有支出紀錄", None
            return fmt_query(rows, title), None

        if name in ("delete_expense", "update_expense"):
            expense_id = check_id(args.get("expense_id"))
            row = db.get_expense(user_id, expense_id)
            if row is None:
                raise ParamError(f"找不到 #{expense_id}，請先查詢確認編號")

            if name == "delete_expense":
                p = Pending("delete", expense_id)
            else:
                # 只檢查有填的欄位；和原本一樣的值不算修改
                checkers = {"date": check_date, "item": check_item,
                            "category": check_category, "amount": check_amount}
                changes = {k: fn(args[k]) for k, fn in checkers.items() if args.get(k) not in (None, "")}
                changes = {k: v for k, v in changes.items() if v != row[k]}
                if not changes:
                    raise ParamError(f"#{expense_id} 沒有要改的內容，請說要改成什麼")
                p = Pending("update", expense_id, changes)

            return f"待確認：{describe(p, user_id)}（尚未執行，系統會顯示按鈕請使用者確認）", p

        return f"不認得的工具：{name}", None
    except AskUser as e:
        return f"{ASK} {e}", None
    except ParamError as e:
        return f"⚠️ {e}", None
