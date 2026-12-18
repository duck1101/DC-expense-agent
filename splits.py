"""多人分帳：工具清單 ＋ 成員辨識 ＋ 執行。

成員辨識：模型填的是名字（「小明」），不用 @。
bot.py 會把伺服器成員整理成 people = {user_id: [顯示名稱, 全域名稱, 使用者名稱]} 傳進來，
這裡用名字比對：剛好一位 → 用他；找不到或有好幾位 → 回 ⚠️ 請使用者確認是哪一位。
別稱（女友、室友）存在 aliases 表，每個使用者各自一份，比對名字前先查。
"""
import re
from datetime import date

import db
from tools import ASK, CATEGORIES, AskUser, ParamError, Pending, check_amount, check_category, check_date, check_item

People = dict[str, list[str]]  # user_id → 這個人的各種名稱

SELF_WORDS = {"我", "自己", "本人", "me"}

_person = {"type": "string", "description": "成員名字，照使用者說的填（例如 小明）；使用者本人填「我」"}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "split_expense",
            "description": "建立多人分帳（有其他人一起分攤時用這個，不要用 add_expense）。"
                           "平分填 participants；不平分填 shares。",
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {"type": "string", "description": "品項，例如 晚餐"},
                    "category": {"type": "string", "enum": CATEGORIES},
                    "total": {"type": "number", "description": "總金額"},
                    "payer": {**_person, "description": "誰付的錢；使用者本人填「我」"},
                    "participants": {"type": "array", "items": _person,
                                     "description": "平分的人（包含付款人自己的話也要列進來）"},
                    "shares": {
                        "type": "array",
                        "description": "不平分時，每個人各分攤多少",
                        "items": {"type": "object",
                                  "properties": {"person": _person, "amount": {"type": "number"}}},
                    },
                    "date": {"type": "string", "description": "日期 YYYY-MM-DD，沒講就不填（今天）"},
                },
                "required": ["item", "category", "total", "payer"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_debts",
            "description": "查詢誰欠誰錢（淨額，互欠會抵銷）與最近的分帳。給 person 只看跟那個人的帳",
            "parameters": {"type": "object", "properties": {"person": _person}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "settle_debt",
            "description": "記錄還款。they_paid_me = 對方還我；i_paid_them = 我還對方。不填 amount = 全部還清",
            "parameters": {
                "type": "object",
                "properties": {
                    "person": _person,
                    "amount": {"type": "number", "description": "還款金額，結清就不填"},
                    "direction": {"type": "string", "enum": ["they_paid_me", "i_paid_them"]},
                },
                "required": ["person", "direction"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_split",
            "description": "刪除一筆分帳，例如 S3",
            "parameters": {
                "type": "object",
                "properties": {"split_id": {"type": "string", "description": "分帳編號，例如 S3"}},
                "required": ["split_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_alias",
            "description": "設定別稱：之後使用者說這個別稱（例如 女友、室友）就代表這位成員",
            "parameters": {
                "type": "object",
                "properties": {
                    "alias": {"type": "string", "description": "別稱，例如 女友"},
                    "person": {**_person, "description": "對應的成員名字，例如 小美"},
                },
                "required": ["alias", "person"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_aliases",
            "description": "列出使用者設定過的別稱",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_alias",
            "description": "刪除一個別稱",
            "parameters": {
                "type": "object",
                "properties": {"alias": {"type": "string", "description": "要刪掉的別稱"}},
                "required": ["alias"],
            },
        },
    },
]

NAMES = {t["function"]["name"] for t in TOOLS}  # llm.py 用來判斷要交給哪個模組執行
ACTIONS = {"split", "settle", "delete_split"}   # bot.py 用來判斷 Pending 要交給哪個模組


# ---------- 成員 ----------

def who(uid: str, viewer: str) -> str:
    """顯示名稱：本人顯示「你」，其他人用記住的名字。"""
    if uid == viewer:
        return "你"
    return db.all_users().get(uid, f"<@{uid}>")


def _label(uid: str, people: People) -> str:
    """候選人清單用：小明（ming_0912）。"""
    names = people.get(uid) or [uid]
    return names[0] if len(names) == 1 or names[-1] == names[0] else f"{names[0]}（{names[-1]}）"


def resolve(value, user_id: str, people: People) -> str:
    """名字 → user_id。不確定就丟 ParamError，請使用者說清楚是哪一位。"""
    name = str(value or "").strip()
    if not name:
        raise ParamError("請說是跟誰")
    # 使用者有 @ 的話，訊息裡是 <@123>，直接拿 id
    m = re.fullmatch(r"<@!?(\d+)>", name)
    if m:
        return m.group(1)
    name = name.lstrip("@").strip()
    if name.lower() in SELF_WORDS:
        return user_id

    key = name.lower()
    # 先查使用者自己設定的別稱（女友、室友…），有就直接用
    alias = db.get_aliases(user_id).get(key)
    if alias:
        return alias
    # 先找名字完全一樣的；沒有才找「名字包含」的（例如 小明 → 小明同學）
    exact = [uid for uid, ns in people.items() if any(n.lower() == key for n in ns)]
    cands = exact or [uid for uid, ns in people.items() if any(key in n.lower() for n in ns)]

    if len(cands) == 1:
        uid = cands[0]
        # 記住名字，之後顯示、私訊辨識用；有同名的人就連使用者名稱一起記，確認時才分得出來
        same_name = sum(1 for ns in people.values() if ns[0] == people[uid][0]) > 1
        db.remember_user(uid, _label(uid, people) if same_name else people[uid][0])
        return uid
    if not cands:
        raise AskUser(f"「{name}」找不到這位成員，可以再說一次名字，或 @ 他一次嗎？")
    options = "、".join(_label(uid, people) for uid in cands[:5])
    raise AskUser(f"「{name}」有 {len(cands)} 位：{options}。請問是哪一位？（可以回名字或使用者名稱）")


def _parse_split_id(value) -> int:
    try:
        return int(str(value).strip().upper().lstrip("S"))
    except ValueError:
        raise ParamError(f"分帳編號「{value}」看不懂，請用 S數字，例如 S3")


def equal_shares(total: float, people: list[str], payer: str) -> dict[str, float]:
    """平分；除不盡的零頭算付款人（付款人沒分攤就算第一個人）。100 三人分 → 34 / 33 / 33。"""
    n = len(people)
    base = total // n if total == int(total) else round(total / n, 2)
    shares = {uid: base for uid in people}
    rest = round(total - base * n, 2)
    shares[payer if payer in shares else people[0]] += rest
    return shares


def fmt_split(s: dict, viewer: str) -> str:
    mine = s["shares"].get(viewer)
    part = f"，你的份 {mine:g} 元" if mine is not None else ""
    return f"S{s['id']} {s['date']} {s['item']} {s['total']:g} 元（{who(s['payer_id'], viewer)}付）{part}"


def _debt_line(other: str, amount: float, viewer: str) -> str:
    if amount > 0:
        return f"{who(other, viewer)} 欠你 {amount:g} 元"
    return f"你欠 {who(other, viewer)} {-amount:g} 元"


# ---------- 待確認動作：顯示 & 執行 ----------

def describe(p: Pending, user_id: str) -> str:
    d = p.data
    if p.action == "split":
        shares = "、".join(f"{who(u, user_id)} {a:g}" for u, a in d["shares"].items())
        owes = "、".join(f"{who(u, user_id)} 欠 {who(d['payer'], user_id)} {a:g}"
                         for u, a in d["shares"].items() if u != d["payer"])
        return (f"建立分帳：{d['date']} {d['item']}（{d['category']}）{d['total']:g} 元，"
                f"{who(d['payer'], user_id)}付\n  分攤：{shares}\n  → {owes}")
    if p.action == "settle":
        return f"還款：{who(d['from'], user_id)} 還 {who(d['to'], user_id)} {d['amount']:g} 元"
    s = db.get_split(p.target_id)
    return f"刪除分帳 {fmt_split(s, user_id)}" if s else f"S{p.target_id}（已不存在）"


def apply(p: Pending, user_id: str) -> str:
    d = p.data
    if p.action == "split":
        sid = db.add_split(user_id, d["payer"], d["date"], d["item"], d["category"], d["total"], d["shares"])
        note = "（你的份也記進個人支出了）" if user_id in d["shares"] else ""
        return f"✅ 已建立分帳 S{sid}：{d['item']} {d['total']:g} 元{note}"
    if p.action == "settle":
        db.add_settlement(d["from"], d["to"], d["amount"], d["date"])
        return f"✅ 已記錄還款：{who(d['from'], user_id)} 還 {who(d['to'], user_id)} {d['amount']:g} 元"
    if db.delete_split(p.target_id):
        return f"🗑️ 已刪除分帳 S{p.target_id}"
    return f"⚠️ S{p.target_id} 已不存在"


# ---------- 執行工具 ----------

def run(name: str, args: dict, user_id: str, people: People) -> tuple[str, Pending | None]:
    """查詢直接執行；建立分帳／還款／刪除分帳回傳 Pending，等按鈕確認。"""
    try:
        if name == "split_expense":
            item = check_item(args.get("item"))
            category = check_category(args.get("category"))
            d = check_date(args.get("date") or date.today().isoformat())
            payer = resolve(args.get("payer") or "我", user_id, people)

            if args.get("shares"):  # 不平分
                shares: dict[str, float] = {}
                for s in args["shares"]:
                    uid = resolve(s.get("person"), user_id, people)
                    shares[uid] = shares.get(uid, 0) + check_amount(s.get("amount"))
                total = round(sum(shares.values()), 2)
                if args.get("total") and abs(check_amount(args["total"]) - total) > 0.01:
                    raise ParamError(f"每個人加起來是 {total:g} 元，和總額 {args['total']} 對不起來")
            else:  # 平分
                total = check_amount(args.get("total"))
                people_ids = list(dict.fromkeys(resolve(x, user_id, people) for x in args.get("participants") or []))
                if not people_ids:
                    raise ParamError("要跟誰分？請說出分攤的人")
                shares = equal_shares(total, people_ids, payer)

            if user_id != payer and user_id not in shares:
                raise ParamError("只能建立你自己有參與（付款或分攤）的分帳")
            if set(shares) | {payer} == {user_id}:
                raise ParamError("這筆只有你自己，請用一般記帳")

            p = Pending("split", data={"date": d, "item": item, "category": category,
                                       "total": total, "payer": payer, "shares": shares})
            return f"待確認：{describe(p, user_id)}（尚未建立，系統會顯示按鈕請使用者確認成員和金額）", p

        if name == "query_debts":
            bal = db.balances(user_id)
            other = resolve(args["person"], user_id, people) if args.get("person") else None
            if other and other != user_id:  # 模型有時會填「我」→ 當成查全部
                line = _debt_line(other, bal[other], user_id) if other in bal else f"你和 {who(other, user_id)} 目前互不相欠"
                splits = db.recent_splits(user_id, other, limit=5)
            else:
                line = "\n".join(_debt_line(o, a, user_id) for o, a in bal.items()) or "目前沒有人欠錢，也沒有欠別人"
                splits = db.recent_splits(user_id, limit=5)
            recent = "\n".join(fmt_split(s, user_id) for s in splits)
            return line + (f"\n最近分帳：\n{recent}" if recent else ""), None

        if name == "settle_debt":
            other = resolve(args.get("person"), user_id, people)
            owed = db.balances(user_id).get(other, 0)  # 正 = 對方欠我
            if args.get("direction") == "they_paid_me":
                frm, to, max_amt = other, user_id, owed
            else:
                frm, to, max_amt = user_id, other, -owed
            if max_amt <= 0:
                raise ParamError(f"{who(frm, user_id)} 目前沒有欠 {who(to, user_id)} 錢")
            amount = check_amount(args["amount"]) if args.get("amount") else max_amt  # 沒填 = 結清
            if amount > max_amt + 0.01:
                raise ParamError(f"還款 {amount:g} 元超過欠款 {max_amt:g} 元")
            # 還款要由「收到錢的人」確認，避免欠錢的人自己宣告還清
            p = Pending("settle", data={"from": frm, "to": to, "amount": amount,
                                        "date": date.today().isoformat()}, confirmer=to)
            return f"待確認：{describe(p, user_id)}（尚未記錄，要等收款人按確認）", p

        if name == "delete_split":
            sid = _parse_split_id(args.get("split_id"))
            s = db.get_split(sid)
            if s is None:
                raise ParamError(f"找不到分帳 S{sid}")
            if user_id not in (s["payer_id"], s["creator_id"]):
                raise ParamError("只有付款人或建立者可以刪除這筆分帳")
            p = Pending("delete_split", sid)
            return f"待確認：{describe(p, user_id)}（尚未刪除，系統會顯示按鈕請使用者確認）", p

        # 別稱：只影響使用者自己的叫法、隨時能改，直接執行不用按鈕
        if name == "set_alias":
            alias = str(args.get("alias") or "").strip().lstrip("@")
            if not alias or len(alias) > 20 or alias.lower() in SELF_WORDS or re.search(r"<@|\d{5,}", alias):
                raise ParamError(f"別稱「{alias}」不能用，請換一個（最多 20 字）")
            uid = resolve(args.get("person"), user_id, people)
            if uid == user_id:
                raise ParamError("不能把別稱設定成自己")
            db.set_alias(user_id, alias, uid)
            return f"已設定別稱：「{alias}」= {who(uid, user_id)}", None

        if name == "list_aliases":
            aliases = db.get_aliases(user_id)
            lines = "\n".join(f"「{a}」= {who(u, user_id)}" for a, u in aliases.items())
            return lines or "還沒有設定任何別稱", None

        if name == "delete_alias":
            alias = str(args.get("alias") or "").strip()
            if db.delete_alias(user_id, alias):
                return f"已刪除別稱「{alias}」", None
            raise ParamError(f"沒有「{alias}」這個別稱")

        return f"不認得的工具：{name}", None
    except AskUser as e:
        return f"{ASK} {e}", None
    except ParamError as e:
        return f"⚠️ {e}", None
