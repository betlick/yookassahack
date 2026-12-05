FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 DB_PATH=/data/bot.db
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
VOLUME ["/data", "/app/logs"]

CMD ["python", "-m", "bot.main"]
