# TODO

舊版完整程式碼在 `reference/`，可以隨時對照。

- [x] 改成 Agent 架構（`llm.run_agent`，上限 5 輪）
- [-] （不做：載入夠快）Ollama 模型常駐（避免閒置約 5 分鐘後被卸載，下次回應要重新載入，約多 4 秒）
  - 方法一：每次 `client.chat(...)` 加參數 `keep_alive`（`-1` = 永不卸載，建議 `"30m"`）
  - 方法二：設定環境變數 `OLLAMA_KEEP_ALIVE=30m` 後重啟 Ollama（對所有模型生效）
  - 確認方式：`ollama ps` 看 UNTIL 欄位

## 接下來的順序

1. [x] 查詢加強（`query_expenses`）
   - 加 `category`、`keyword` 篩選（「這個月餐飲花多少」「午餐花多少」）
   - 結果加分類統計（餐飲 60%、交通 20%…）
   - 沒講日期 → 預設本月
2. [x] 分帳（新資料表，同一個 `expenses.db`）
   - 別稱表 `aliases`（「女友是小美」，找不到成員時回答會自動記住）
   - `split_expense` 建立分帳（「晚餐 900 跟 @A @B 平分」）
   - `query_debts` 誰欠誰
   - `settle_debt` 還款（收款人按確認）
   - `delete_split` 刪除分帳
3. [x] Docker 部署（`Dockerfile`、`.dockerignore`、`compose.yaml`，資料庫在 `data/`）
   - 寫 `Dockerfile`（python base image → 安裝 requirements → `python bot.py`）
   - `.env` 不要包進 image：用 `docker run --env-file .env` 或 compose 的 `env_file` 帶入
   - 加 `.dockerignore`（排除 `.env`、`__pycache__`、`expenses.db`、`reference/`）
   - SQLite 資料庫移到 `data/` 並掛 volume，不然容器刪掉資料就不見
   - 容器內連 Ollama：`OLLAMA_HOST` 改成 `http://host.docker.internal:11434`
   - 啟動：`docker compose up -d --build`；看 log：`docker compose logs -f`；停止：`docker compose down`
   - 進階：用 compose 把 Ollama 也一起放進容器（要設定 GPU）
