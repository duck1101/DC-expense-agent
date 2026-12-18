"""呼叫本地 Ollama 模型。"""
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from dotenv import load_dotenv
from ollama import AsyncClient

import splits
import tools

TOOLS = tools.TOOLS + splits.TOOLS  # 個人記帳 ＋ 分帳

log = logging.getLogger("agent")

# 1. 讀設定（這裡也呼叫 load_dotenv，不管誰先 import 都讀得到 .env）
load_dotenv()
# 系統環境變數 OLLAMA_HOST=0.0.0.0 會優先於 .env（load_dotenv 不覆蓋已存在的變數）
# 0.0.0.0 是伺服器「監聽」用的位址，用戶端連不上，要換成 127.0.0.1
HOST = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").replace("0.0.0.0", "127.0.0.1")
MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:9b-q4_K_M")

# 2. 建立用戶端（用 AsyncClient，等模型回答時才不會卡住 Discord）
client = AsyncClient(host=HOST)

def system_prompt() -> str:
    # 每次都重新算日期，bot 跨日開著也不會錯
    today = date.today()
    monday = today - timedelta(days=today.weekday())
    return f"""你是記帳助理，用繁體中文簡短回答。
今天是 {today.isoformat()}，昨天是 {(today - timedelta(days=1)).isoformat()}。
「這個月」= {today.replace(day=1).isoformat()} ~ {today.isoformat()}（要包含今天）。
「本週」= {monday.isoformat()} ~ {today.isoformat()}；「上週」= {(monday - timedelta(days=7)).isoformat()} ~ {(monday - timedelta(days=1)).isoformat()}。
規則：
0. 之前的對話只是上下文，只執行使用者「最新一句」的要求，不要重複記錄已經記過的支出。
1. 記帳、查詢、修改、刪除都「必須」呼叫工具；沒有呼叫工具前，絕對不要說「已記錄」「已修改」「已刪除」。
2. 使用者說出花費就呼叫 add_expense（沒講日期用今天）；一句話有多筆就呼叫多次。
3. 問花了多少、看紀錄就呼叫 query_expenses；要刪除就呼叫 delete_expense；要修改就呼叫 update_expense（只填要改的欄位）。
   delete_expense、update_expense 不會馬上執行，系統會顯示按鈕讓使用者確認，
   所以不用先問使用者「確定嗎」，也不要說「已刪除」「已修改」。
4. 日期一律換算成 YYYY-MM-DD；分類依品項判斷。
5. 缺少金額時不要呼叫工具，用一句話詢問。
6. 工具執行完你會看到結果：成功就依結果簡短回覆（查詢要列出總額、分類統計與明細）；
   結果以 ⚠️ 開頭代表沒有成功，能自己修正就重新呼叫；不能修正就把原因轉告使用者
   （例如找不到成員、有好幾位同名成員 → 把候選人列給使用者，請他說清楚是哪一位）。
7. 多人分帳：有其他人一起分攤 → split_expense（不要用 add_expense）。
   人名照使用者說的填（不需要 @），使用者本人填「我」；別稱（女友、室友…）也照原樣填，系統會自己對應。
8. 使用者說「X 是 Y」「把 Y 叫做 X」「以後 X 指的是 Y」→ set_alias(alias=X, person=Y)，會直接生效。
   split_expense、settle_debt、delete_split 也會顯示按鈕確認，不要說「已建立」「已記錄還款」「已刪除」。

範例（輸入 → 工具呼叫）：
・昨天午餐 120 → add_expense(date={(today - timedelta(days=1)).isoformat()}, item=午餐, category=餐飲, amount=120)
・早餐漢堡 50 捷運 30 → add_expense(date={today.isoformat()}, item=早餐漢堡, category=餐飲, amount=50)
                      + add_expense(date={today.isoformat()}, item=捷運, category=交通, amount=30)
・這個月花多少？ → query_expenses(start_date={today.replace(day=1).isoformat()}, end_date={today.isoformat()})
・刪掉 #12 → delete_expense(expense_id=12)
・把 #12 改成 150 → update_expense(expense_id=12, amount=150)
・#12 其實是前天的 → update_expense(expense_id=12, date={(today - timedelta(days=2)).isoformat()})
・昨天的午餐改成 150 → 先 query_expenses 查昨天，找到午餐 #編號 → 直接 update_expense(expense_id=該編號, amount=150)
・刪掉昨天的午餐 → 先 query_expenses(start_date={(today - timedelta(days=1)).isoformat()}, end_date={(today - timedelta(days=1)).isoformat()})
                  只找到一筆午餐（例如 #7）→ 不要回覆使用者，下一步直接呼叫 delete_expense(expense_id=7)
                  找到多筆午餐 → 列出來請使用者指定 #編號，不要自己猜
・午餐 → 不呼叫工具，回「午餐多少錢？」
・這個月餐飲花多少？ → query_expenses(category=餐飲)
・上週午餐花多少？ → query_expenses(start_date={(monday - timedelta(days=7)).isoformat()}, end_date={(monday - timedelta(days=1)).isoformat()}, keyword=午餐)

分帳範例：
・晚餐 900 我付的，跟小明、小華平分 → split_expense(item=晚餐, category=餐飲, total=900, payer=我, participants=[我, 小明, 小華])
・我幫小明付了計程車 200 → split_expense(item=計程車, category=交通, total=200, payer=我, participants=[小明])
・KTV 1200 小明付的，我 500 小華 700 → split_expense(item=KTV, category=娛樂, total=1200, payer=小明, shares=[{{person:我, amount:500}}, {{person:小華, amount:700}}])
・誰欠我錢？ → query_debts()
・我跟小明的帳 → query_debts(person=小明)
・小明還我 300 → settle_debt(person=小明, amount=300, direction=they_paid_me)
・我還小華 150 → settle_debt(person=小華, amount=150, direction=i_paid_them)
・跟小明結清 → 先 query_debts(person=小明) 看是誰欠誰，再 settle_debt(person=小明, direction=欠錢那方付給對方)
・刪掉分帳 S2 → delete_split(split_id=S2)
・晚餐 600 我付的，跟女友平分 → split_expense(item=晚餐, category=餐飲, total=600, payer=我, participants=[我, 女友])

別稱範例：
・女友是小美 → set_alias(alias=女友, person=小美)
・以後室友指的是 @阿華 → set_alias(alias=室友, person=@阿華)
・我設了哪些別稱？ → list_aliases()
・刪掉別稱 室友 → delete_alias(alias=室友)"""


MAX_STEPS = 5  # 最多呼叫模型幾次，避免模型卡住無限循環

# 安全網：模型聲稱完成某動作，但「那個工具」這次根本沒被成功執行（幻覺）
# 說了這些字眼 → 右邊「其中一個」工具一定要成功執行過
_DONE = r"已(為您|幫你|幫您|經|成功|完成)?"
FAKE_DONE = [
    (re.compile(_DONE + r"(記錄|記帳|紀錄|新增|登記|記下)|記錄好了|幫你記"),
     {"add_expense", "split_expense", "settle_debt"}),
    (re.compile(_DONE + r"(刪除|刪掉|移除)"), {"delete_expense", "delete_split", "delete_alias"}),
    (re.compile(_DONE + r"(修改|更改|更新|改成|改為)"), {"update_expense"}),
    (re.compile(_DONE + r"(建立|新增)?分帳|已分好"), {"split_expense"}),
    (re.compile(_DONE + r"(結清|還款|還清)"), {"settle_debt"}),
    (re.compile(_DONE + r"(設定|設好|記住)別稱|別稱.{0,10}(設定|記住)了"), {"set_alias"}),
    # 回答「有哪些別稱」卻沒查（模型自己編「沒有設定過別稱」）
    (re.compile(r"(沒有|尚未|還沒|未曾).{0,6}別稱|別稱(是|有)[：:]"), {"list_aliases", "set_alias", "delete_alias"}),
    # 模仿確認訊息的格式（上下文裡看過）卻沒呼叫工具 → 使用者會看到文字卻沒有按鈕
    # 模仿「同名成員／找不到成員」的提問格式，卻沒呼叫工具
    (re.compile(r"有 \d+ 位|找不到這位成員"), {"split_expense", "query_debts", "settle_debt", "set_alias"}),
    (re.compile(r"按鈕|確認訊息|請確認以下|按下?確認|待確認|建立分帳：|分攤：|還款："),
     {"split_expense", "settle_debt", "delete_split", "update_expense", "delete_expense"}),
]


# 3. Agent 迴圈：模型呼叫工具 → 把結果丟回給模型 → 模型決定繼續呼叫工具或回覆使用者
@dataclass
class AgentResult:
    text: str                                                 # 要回覆使用者的文字
    pending: list[tools.Pending] = field(default_factory=list)  # 等按鈕確認才執行的修改／刪除
    ask_name: str = ""  # 不確定是哪位成員時，問的是哪個名字（bot.py 用來把使用者的回答代回原句）


async def run_agent(text: str, user_id: str, history: list[dict] | None = None,
                    people: splits.People | None = None) -> AgentResult:
    """people：可以分帳的成員 {user_id: [名稱…]}，由 bot.py 提供，用來把名字對應到人。"""
    messages: list = [
        {"role": "system", "content": system_prompt()},
        *(history or []),                   # 之前的對話（上下文）
        {"role": "user", "content": text},  # 這次說的話
    ]
    done_tools: set[str] = set()  # 這次「成功」執行過的工具（結果不是 ⚠️）
    pending: list[tools.Pending] = []  # 模型提出的修改／刪除，等使用者按按鈕確認
    for step in range(1, MAX_STEPS + 1):
        # 回覆關閉 think 提升速度；tools 讓模型知道有哪些工具可用
        resp = await client.chat(model=MODEL, messages=messages, tools=TOOLS, think=False)
        msg = resp.message
        messages.append(msg)  # 模型這一輪說的話（含 tool_calls）也要放進對話紀錄

        # 沒有呼叫工具 → 模型已經準備好回覆使用者，結束迴圈
        if not msg.tool_calls:
            # 安全網：說「已記錄／已刪除」，對應的工具卻沒成功執行 → 提醒模型，讓迴圈繼續
            fake = sorted({"／".join(sorted(names)) for pattern, names in FAKE_DONE
                           if not names & done_tools and pattern.search(msg.content or "")})
            if fake:
                log.warning("step %d: 模型假裝完成 %s，要求重新呼叫工具：%r", step, fake, msg.content)
                messages.append({
                    "role": "user",
                    "content": f"（系統）你沒有成功呼叫 {'、'.join(fake)}，資料沒有改變，也沒有顯示按鈕。"
                               "請直接呼叫正確的工具：修改、刪除、分帳、還款都會自動顯示確認按鈕，不用先問使用者。"
                               "只有缺少必要資訊時才詢問使用者，而且不要說已完成。",
                })
                continue
            log.info("step %d: 回覆 %r", step, msg.content)
            return AgentResult(msg.content or "抱歉，我沒聽懂，可以再說一次嗎？", pending)

        # 有呼叫工具 → 由 Python 執行，結果用 role=tool 交回給模型
        for call in msg.tool_calls:
            args = dict(call.function.arguments)
            if call.function.name in splits.NAMES:  # 分帳工具在 splits.py
                result, p = splits.run(call.function.name, args, user_id, people or {})
            else:
                result, p = tools.run(call.function.name, args, user_id)
            log.info("step %d: %s %s → %s", step, call.function.name, args, result)
            if result.startswith(tools.ASK):
                # 一定要使用者回答（例如同名成員）→ 程式直接問，不讓模型轉述或自己猜
                question = result.removeprefix(tools.ASK).strip()
                m = re.match(r"「(.+?)」", question)
                return AgentResult(question, pending, ask_name=m.group(1) if m else "")
            if not result.startswith(("⚠️", tools.ASK)):
                done_tools.add(call.function.name)
            if p and p not in pending:  # 同一個動作只放一次
                pending.append(p)
            messages.append({"role": "tool", "tool_name": call.function.name, "content": result})

    return AgentResult("抱歉，這句話我處理不了，可以換個說法嗎？", pending)
