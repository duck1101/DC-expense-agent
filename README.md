# Discord 自然語言個人記帳 Agent

不用記指令格式，直接用平常說話的方式記帳：「昨天午餐 120」、「這個月餐飲花多少？」、「晚餐 600 我付的，跟女友平分」。

Bot 透過本地 Ollama 模型判斷使用者想做什麼，以 tool calling 呼叫工具，由 Python 檢查參數後寫入 SQLite。模型和資料都留在自己的電腦上。

![流程圖](flowchart.png)

## 功能

### 個人記帳

| 你說 | Bot 會做什麼 |
|---|---|
| 昨天午餐 120 | 換算日期，自動分類為「餐飲」 |
| 早餐漢堡 50 捷運 30 | 一句話記兩筆 |
| 午餐 | 缺少金額，反問「多少錢？」，回答後補完 |
| 這個月餐飲花多少？ | 總額、分類占比與明細（含 `#編號`） |
| 上週午餐花多少？ | 依期間和品項關鍵字查詢 |
| 把 #12 改成 150 | 顯示確認按鈕，按下才修改 |
| 刪掉昨天的午餐 | 先查出是哪一筆，再顯示確認按鈕 |

分類：餐飲、交通、購物、娛樂、居住、醫療、教育、其他。

### 多人分帳

直接說名字就好，不需要 @。Bot 會從伺服器成員中找出是誰，找不到或有同名的人時會反問。

| 你說 | Bot 會做什麼 |
|---|---|
| 晚餐 600 我付的，跟小美平分 | 建立分帳，確認後你的那一份也記入個人支出 |
| KTV 1200 小明付的，我 500 小華 700 | 不平分，各自記錄分攤金額 |
| 誰欠我錢？ / 我跟小明的帳 | 列出淨額（互欠自動抵銷）與最近的分帳 |
| 小明還我 300 / 我還小華 150 | 記錄還款，由**收款人**按確認 |
| 跟小明結清 | 不填金額，還清全部欠款 |
| 刪掉分帳 S2 | 只有付款人或建立者可以刪除 |

### 別稱

| 你說 | Bot 會做什麼 |
|---|---|
| 女友是小美 | 之後說「女友」就代表小美 |
| 我設了哪些別稱？ | 列出所有別稱 |
| 刪掉別稱 女友 | 刪除別稱 |

別稱每個人各自一份。分帳時說出找不到的名字，Bot 問到是誰之後也會自動記成別稱。

## 設計重點

- **Agent 迴圈**：模型可以連續呼叫工具，例如先查詢昨天的支出、找到編號後再刪除；每句話最多 5 輪。
- **不信任模型輸出**：日期、金額、分類都由 Python 再檢查一次，加總由 SQL 計算。
- **確認按鈕**：修改、刪除、建立分帳、還款都要按確認才寫入；確認訊息由程式產生，不讓模型自己寫。
- **防止假裝完成**：模型回覆「已記錄」「已刪除」，對應的工具卻沒有成功執行時，程式會要求它重新呼叫工具。
- **短期上下文**：每位使用者保留最近 6 則訊息，只存使用者的話和最後回覆，不存工具過程，避免重複記帳；說「取消」或「清除」可清空。

## 檔案

| 檔案 | 內容 |
|---|---|
| `bot.py` | Discord Bot：接收訊息、上下文、成員清單、確認按鈕 |
| `llm.py` | 系統提示詞與 Agent 迴圈（呼叫 Ollama、執行工具、偵測假裝完成） |
| `tools.py` | 個人記帳工具與參數檢查 |
| `splits.py` | 分帳、還款、別稱工具與成員辨識 |
| `db.py` | SQLite 資料表與查詢 |
| `Dockerfile`、`compose.yaml` | Docker 部署設定 |

## 安裝與執行

### 1. 準備 Ollama

安裝 [Ollama](https://ollama.com) 並下載模型（本專案使用 `qwen3:14b`，可在 `.env` 更換）：

```bash
ollama pull qwen3:14b
```

### 2. 建立 Discord Bot

1. 到 [Discord Developer Portal](https://discord.com/developers/applications) 建立 Application，在 **Bot** 頁面取得 Token。
2. 同一頁開啟 **Message Content Intent** 和 **Server Members Intent**，沒開的話 Bot 會無法啟動。
3. 在 **OAuth2 → URL Generator** 勾選 `bot`，權限勾選 Send Messages、Read Message History，用產生的網址把 Bot 加入伺服器。

### 3. 設定 `.env`

複製 `.env.example` 為 `.env` 並填入：

| 變數 | 說明 |
|---|---|
| `DISCORD_TOKEN` | Bot 的 Token（必填） |
| `CHANNEL_IDS` | 選填，Bot 會回應這些頻道的所有訊息，多個用逗號分隔；私訊和 @Bot 永遠有效 |
| `OLLAMA_HOST` | Ollama 位址，預設 `http://localhost:11434` |
| `OLLAMA_MODEL` | 使用的模型，例如 `qwen3:14b` |

`.env` 含有 Token，已列在 `.gitignore`，不會上傳。

### 4-A. 用 Docker 執行（背景執行）

```bash
docker compose up -d --build
```

- 查看紀錄：`docker compose logs -f`
- 停止：`docker compose down`

說明：

- Ollama 直接裝在主機上（使用 GPU），容器透過 `host.docker.internal` 連線。如果連不上，把 Ollama 的 `OLLAMA_HOST` 環境變數設成 `0.0.0.0` 後重啟 Ollama。
- 資料庫存在主機的 `data/` 資料夾，容器重建也不會遺失。
- 容器時區設為 `Asia/Taipei`，「今天」「這個月」才不會差 8 小時。
- `restart: unless-stopped` 讓 Bot 當掉或電腦重開後自動重啟；Docker Desktop 需設定為登入時啟動。

### 4-B. 直接執行

需要 Python 3.12：

```bash
pip install -r requirements.txt
```

```bash
python bot.py
```

不要同時用兩種方式執行，否則兩個 Bot 都會回應，同一筆帳可能被記兩次。

## 使用方式

私訊 Bot、在訊息中 @Bot，或在 `CHANNEL_IDS` 指定的頻道直接說話。

## 限制

- 模型在本機執行，電腦和 Ollama 必須開著，Bot 才能回應。
- 在伺服器頻道查詢時，其他成員看得到明細；私訊 Bot 才是私密的。
- 上下文只存在記憶體，Bot 重啟後會清空。
