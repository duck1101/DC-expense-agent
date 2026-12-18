"""離線測試：python test_tools.py        （只測參數檢查＋SQLite）
            python test_tools.py --llm  （再用本地 Ollama 跑幾句真實輸入）"""
import asyncio
import sys
import tempfile
from datetime import date
from pathlib import Path

import db

db.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"
db.init_db()

import tools  # noqa: E402

TODAY = date(2026, 12, 11)
U = "tester"


def check(cond, msg):
    print(("  ✔ " if cond else "  ✘ ") + msg)
    if not cond:
        check.failed += 1


check.failed = 0

print("新增")
o = tools.run("add_expense", {"date": "昨天", "item": "午餐", "category": "餐飲", "amount": "120"}, U, TODAY)
check(o.kind == "done" and "2026-12-10" in o.text, "昨天午餐 120 → 2026-12-10")
tools.run("add_expense", {"date": "2026-12-11", "item": "捷運", "category": "交通", "amount": 30}, U, TODAY)
tools.run("add_expense", {"date": "2026-12-01", "item": "晚餐", "category": "餐飲", "amount": 200}, U, TODAY)
tools.run("add_expense", {"date": "2026-11-20", "item": "午餐", "category": "餐飲", "amount": 90}, U, TODAY)

print("參數錯誤 → 請使用者補充")
check(tools.run("add_expense", {"item": "午餐", "category": "餐飲"}, U, TODAY).kind == "ask", "缺金額")
check(tools.run("add_expense", {"item": "午餐", "category": "餐飲", "amount": -5}, U, TODAY).kind == "ask", "負數金額")
check(tools.run("add_expense", {"item": "午餐", "category": "吃飯", "amount": 5}, U, TODAY).kind == "ask", "不存在的分類")
check(tools.run("add_expense", {"date": "2027-01-01", "item": "x", "category": "其他", "amount": 5}, U, TODAY).kind == "ask", "未來日期")

print("查詢")
o = tools.run("query_expenses", {"category": "餐飲"}, U, TODAY)
check("$320" in o.text, "本月餐飲 = 320（不含 11 月）")
o = tools.run("query_expenses", {"start_date": "2026-11-01", "end_date": "2026-12-31"}, U, TODAY)
check("$440" in o.text and "交通" in o.text, "11~12 月合計 440，含分類統計")

print("修改／刪除 → 需要確認")
o = tools.run("update_expense", {"keyword": "午餐"}, U, TODAY)
check(o.kind == "ask", "沒說改成什麼 → 補充")
o = tools.run("update_expense", {"keyword": "午餐", "new_amount": 150}, U, TODAY)
check(o.kind == "ask" and "多筆" in o.text, "兩筆午餐 → 請指定編號")
o = tools.run("update_expense", {"start_date": "昨天", "end_date": "昨天", "keyword": "午餐", "new_amount": 150}, U, TODAY)
check(o.kind == "confirm", "昨天的午餐 → 確認按鈕")
check(db.get_expense(U, o.row["id"])["amount"] == 120, "確認前資料沒變")
tools.apply_confirmed(o, U)
check(db.get_expense(U, o.row["id"])["amount"] == 150, "確認後改為 150")
o = tools.run("delete_expense", {"expense_id": "#2"}, U, TODAY)
check(o.kind == "confirm", "刪除 #2 → 確認按鈕")
tools.apply_confirmed(o, U)
check(db.get_expense(U, 2) is None, "已刪除")
check(tools.run("delete_expense", {"expense_id": 1}, "someone_else", TODAY).kind == "ask", "別人的記錄找不到")


print("多人分帳")
M = {"小明": "111", "小華": "222"}
db.remember_user("111", "小明"); db.remember_user("222", "小華")
o = tools.run("split_expense", {"item": "晚餐", "category": "餐飲", "total": 900,
              "participants": ["我", "@小明", "@小華"]}, U, TODAY, M)
check(o.kind == "done" and "S1" in o.text, "晚餐 900 三人平分 → S1")
check(db.get_split(1)["shares"] == {U: 300, "111": 300, "222": 300}, "每人 300")
check(any(e["split_id"] == 1 and e["amount"] == 300 for e in db.find_expenses(U)), "我的 300 記入個人支出")
o = tools.run("split_expense", {"item": "計程車", "total": 100, "participants": ["我", "小明", "小華"]}, U, TODAY, {})
check(db.get_split(2)["shares"][U] == 34, "100 三人分：零頭給付款人（34/33/33），不 @ 也認得出")
o = tools.run("split_expense", {"item": "KTV", "total": 1200, "payer": "@小明",
              "shares": [{"person": "我", "amount": 500}, {"person": "@小明", "amount": 700}]}, U, TODAY, M)
check(o.kind == "done", "小明付 KTV 1200，我 500 小明 700")
check(tools.run("split_expense", {"item": "x", "total": 100, "shares": [{"person": "我", "amount": 30},
               {"person": "@小明", "amount": 30}]}, U, TODAY, M).kind == "ask", "金額加總不符 → 補充")
check(tools.run("split_expense", {"item": "x", "total": 100, "participants": ["@阿貓"]}, U, TODAY, M).kind == "ask",
      "不認識的人 → 請 @")
check(tools.run("split_expense", {"item": "x", "total": 100, "participants": ["我"]}, U, TODAY, M).kind == "ask",
      "只有自己 → 不是分帳")
check(tools.run("split_expense", {"item": "x", "total": 100, "payer": "@小明", "participants": ["@小華"]},
               U, TODAY, M).kind == "ask", "不能建立自己沒參與的分帳")

bal = db.balances(U)
check(bal == {"111": 300 + 33 - 500, "222": 300 + 33}, f"餘額：小明 {bal.get('111')}（互抵）、小華 {bal.get('222')}")
o = tools.run("query_debts", {}, U, TODAY, M)
check("你欠 <@111> **$167**" in o.text and "<@222> 欠你 **$333**" in o.text, "query_debts 顯示誰欠誰")

o = tools.run("settle_debt", {"person": "@小華", "amount": 500}, U, TODAY, M)
check(o.kind == "ask" and "超過" in o.text, "還款超過欠款 → 補充")
o = tools.run("settle_debt", {"person": "@小華", "amount": 200}, U, TODAY, M)
check(o.kind == "confirm" and o.confirmer_id == U, "小華還我 200 → 由我（收款人）確認")
tools.apply_confirmed(o, U)
check(db.balances(U)["222"] == 133, "小華剩欠 133")
o = tools.run("settle_debt", {"person": "@小明"}, U, TODAY, M)
check(o.kind == "confirm" and o.confirmer_id == "111" and o.payload["amount"] == 167,
      "我還小明（不填金額=全部 167）→ 要小明確認")
tools.apply_confirmed(o, "111")
check("111" not in db.balances(U), "和小明結清")
check(tools.run("settle_debt", {"person": "@小明"}, U, TODAY, M).kind == "ask", "已結清再還 → 提示沒有欠款")

check(tools.run("delete_split", {"split_id": "S1"}, "222", TODAY, M).kind == "ask", "小華不能刪別人付的分帳")
o = tools.run("delete_split", {"split_id": "S1"}, U, TODAY, M)
check(o.kind == "confirm", "付款人刪除 S1 → 確認")
tools.apply_confirmed(o, U)
check(db.get_split(1) is None and not any(e["split_id"] == 1 for e in db.find_expenses(U)), "S1 與對應個人支出都刪除")

if "--llm" in sys.argv:
    import llm

    async def demo():
        print(f"\n本地模型 {llm.MODEL}")
        for s in ["昨天午餐 120", "今天捷運 30 晚餐 180", "這個月餐飲花多少？", "把 #3 改成 250", "刪掉昨天的午餐", "午餐", "你好",
                  "晚餐 900 我付的，跟 @小明 @小華 平分", "我幫 @小明 付了計程車 200",
                  "KTV 1200 @小明 付的，我 500 小華 700", "誰欠我錢？", "@小明 還我 300",
                  "我還 @小華 150", "跟 @小明 結清", "刪掉分帳 S2"]:
            r = await llm.ask([{"role": "user", "content": s}], TODAY)
            print(f"  「{s}」→", [(c.name, c.arguments) for c in r.tool_calls] or r.text)

    asyncio.run(demo())

print("\n全部通過 ✅" if not check.failed else f"\n{check.failed} 項失敗 ❌")
sys.exit(1 if check.failed else 0)
