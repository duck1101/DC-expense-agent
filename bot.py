import logging
import os
import re
import signal
from collections import defaultdict, deque

import discord
from dotenv import load_dotenv

import db
import llm
import splits
import tools

# 讓 llm.py 的 Agent 每一步 log 印在終端機
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # 不印每次呼叫 Ollama 的 HTTP log

# 1. 讀 .env
load_dotenv()  # 要先執行才能讀.env
TOKEN = os.getenv("DISCORD_TOKEN")
CHANNEL_IDS = {int(x) for x in os.getenv("CHANNEL_IDS", "").replace(" ", "").split(",") if x}

# 上下文：user_id → 最近 6 則訊息（3 來 3 回），超過自動丟掉最舊的；只存在記憶體，重開 bot 就清空
HISTORY_LEN = 6
histories: dict[str, deque] = defaultdict(lambda: deque(maxlen=HISTORY_LEN))
# 正在問「是哪位成員」
asking: dict[str, tuple[str, str, bool]] = {}  # user_id → (原句, 問的名字, 是不是「找不到」)

# 2. intents：要求權限
intents = discord.Intents.default()
intents.message_content = True
# 讀取伺服器成員清單，分帳時才能用「名字」找人（不用 @）
# Developer Portal → Bot → Server Members Intent 也要開，不然啟動會失敗
intents.members = True

# 3. client：和 DC 連線
# 預設不 @ 通知任何人（<@id> 仍會顯示成名字）；只有請對方確認還款時才通知
NO_PING = discord.AllowedMentions.none()
client = discord.Client(intents=intents, allowed_mentions=NO_PING)

@client.event
# 當機器人完成啟動
async def on_ready():
    # 確認上線
    assert client.user is not None  # 告訴 Pylance：這裡一定已登入
    print(f"已登入：{client.user}（id={client.user.id}）")


def handler(p: tools.Pending):
    """Pending 要交給哪個模組顯示／執行：分帳動作 → splits，個人支出 → tools。"""
    return splits if p.action in splits.ACTIONS else tools


class ConfirmView(discord.ui.View):
    """修改／刪除／分帳前的「確認／取消」按鈕，2 分鐘沒按就失效。

    確認：只有 confirmer 能按（一般是本人；還款是收款人，避免欠錢的人自己宣告還清）
    取消：發起人或 confirmer 都能按
    """

    def __init__(self, user_id: str, confirmer: str, pending: list[tools.Pending]):
        super().__init__(timeout=120)
        self.user_id = user_id      # 發起人
        self.confirmer = confirmer  # 可以按確認的人
        self.pending = pending
        self.message: discord.Message | None = None  # 送出後再填，逾時要用來停用按鈕

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # 每次按按鈕都會先經過這裡：不是相關的人就擋下
        if str(interaction.user.id) not in (self.user_id, self.confirmer):
            await interaction.response.send_message("這不是你的確認喔", ephemeral=True)
            return False
        return True

    async def finish(self, interaction: discord.Interaction, text: str) -> None:
        # 停用按鈕（避免重複按），並把訊息改成結果
        for child in self.children:
            child.disabled = True  # type: ignore[attr-defined]
        await interaction.response.edit_message(content=text, view=self)
        histories[self.user_id].append({"role": "assistant", "content": text})  # 讓模型知道結果
        self.stop()

    @discord.ui.button(label="確認", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if str(interaction.user.id) != self.confirmer:
            await interaction.response.send_message("要等對方按確認喔", ephemeral=True)
            return
        # 按下確認才真正寫入資料庫
        lines = [handler(p).apply(p, self.user_id) for p in self.pending]
        await self.finish(interaction, "\n".join(lines))

    @discord.ui.button(label="取消", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.finish(interaction, "已取消，資料沒有變動")

    async def on_timeout(self) -> None:
        # 2 分鐘沒人按 → 停用按鈕
        histories[self.user_id].append({"role": "assistant", "content": "逾時沒有確認，資料沒有變動"})
        if self.message:
            await self.message.edit(content="⌛ 逾時，資料沒有變動", view=None)


def should_handle(message: discord.Message) -> bool:
    # 私訊、@Bot、或在 CHANNEL_IDS 指定的頻道才回應。
    if isinstance(message.channel, discord.DMChannel):
        return True
    if client.user in message.mentions:
        return True
    return message.channel.id in CHANNEL_IDS


def build_people(message: discord.Message) -> splits.People:
    """可以分帳的成員：{user_id: [伺服器暱稱, 顯示名稱, 使用者名稱]}。
    伺服器訊息 → 這個伺服器的成員；私訊 → 和使用者同在的伺服器成員。再加上記住過的名字。"""
    if message.guild:
        guilds = [message.guild]
    else:
        guilds = [g for g in client.guilds if g.get_member(message.author.id)]
    people: splits.People = {}
    for g in guilds:
        for m in g.members:
            if m.bot:
                continue
            names = [n for n in (m.display_name, m.global_name, m.name) if n]
            people[str(m.id)] = list(dict.fromkeys(names))  # 去掉重複的名字、保留順序
    for uid, name in db.all_users().items():
        people.setdefault(uid, [name])
    return people


@client.event
# 當頻道有新訊息
async def on_message(message: discord.Message):
    # 排除機器人本身的訊息，避免無限循環
    if client.user is None or message.author == client.user:
        return
    # 只在指定頻道回覆
    if not should_handle(message):
        return

    # 把訊息裡的 @Bot 拿掉，只留下使用者真正說的話（@其他人 保留 <@id>，分帳時直接對應到人）
    text = message.content.replace(f"<@{client.user.id}>", "").replace(f"<@!{client.user.id}>", "").strip()
    if not text:
        return

    user_id = str(message.author.id)
    db.remember_user(user_id, message.author.display_name)  # 記住名字，分帳顯示用
    history = histories[user_id]

    # 「取消」→ 清空上下文
    if text in ("取消", "清除"):
        history.clear()
        await message.reply("已清除對話紀錄")
        return

    # 剛剛問了「是哪位成員」，使用者回了一個名字 → 直接代回原句，例如
    # 「計程車 200 跟小美平分」＋「mei_b」→「計程車 200 跟mei_b平分」（比讓模型自己拼回去可靠）
    model_text = text
    people = build_people(message)
    if user_id in asking:
        original, name, not_found = asking.pop(user_id)
        is_mention = re.fullmatch(r"<@!?\d+>", text)  # 也可以直接 @ 他
        if is_mention or (len(text) <= 20 and not any(c.isdigit() for c in text)):  # 像是在回答名字，不是新的一句
            answer = text.removeprefix("是").removesuffix("那位").strip()
            model_text = original.replace(name, answer, 1)
            # 原本的名字找不到（例如「女友」），使用者告訴我們是誰 → 記成別稱，下次直接認得
            if not_found:
                try:
                    db.set_alias(user_id, name, splits.resolve(answer, user_id, people))
                except tools.ParamError:  # 回答的名字也認不出來 → 不記
                    pass

    # 交給 Agent：模型自己決定要呼叫哪些工具、幾次，最後回一段文字
    async with message.channel.typing():  # 顯示「正在輸入…」
        result = await llm.run_agent(model_text, user_id, list(history), people)
    if result.ask_name:
        asking[user_id] = (model_text, result.ask_name, "找不到" in result.text)

    if result.pending:
        # 模型提出修改／刪除／分帳 → 由 Python 產生確認訊息＋按鈕（不用模型的文字，避免它說「已完成」）
        # 依「誰要按確認」分組：自己確認的放一起；還款要收款人確認，另外發一則並 @ 他
        groups: dict[str, list[tools.Pending]] = defaultdict(list)
        for p in result.pending:
            groups[p.confirmer or user_id].append(p)
        for confirmer, ps in groups.items():
            body = "\n".join(handler(p).describe(p, user_id) for p in ps)
            if confirmer == user_id:
                answer, ping = f"請確認以下變動：\n{body}", NO_PING
            else:
                answer = f"<@{confirmer}> 請確認以下變動（只有你能按確認）：\n{body}"
                ping = discord.AllowedMentions(users=[discord.Object(int(confirmer))])
            view = ConfirmView(user_id, confirmer, ps)
            view.message = await message.reply(answer, view=view, allowed_mentions=ping)
        # 存進上下文的是說明，不是確認訊息本身（避免模型下次模仿格式、卻沒呼叫工具）
        answer = ""  # 不存確認訊息（模型會模仿格式）；按下確認／取消／逾時後，結果才存進上下文
    else:
        answer = result.text
        await message.reply(answer)

    # 把這一輪存進上下文（只存使用者的話和最後回覆，不存工具過程）
    history.append({"role": "user", "content": model_text})
    if answer:
        history.append({"role": "assistant", "content": answer})


# 啟動
if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("找不到 DISCORD_TOKEN，請確認 .env")
    db.init_db()  # 建立資料表（已存在就跳過）

    # docker compose down 會送 SIGTERM；當成 Ctrl+C 處理，discord.py 就會正常關閉連線、立刻顯示離線
    def _stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _stop)

    client.run(TOKEN, log_handler=None)
