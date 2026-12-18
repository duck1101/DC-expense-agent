FROM python:3.12-slim

# 時區設成台灣，「今天」「這個月」才不會差 8 小時；PYTHONUNBUFFERED 讓 log 立刻顯示
ENV TZ=Asia/Taipei \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# 先只複製 requirements.txt 安裝套件：程式碼改了但套件沒變時，這層會用快取，build 比較快
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py .

CMD ["python", "bot.py"]
