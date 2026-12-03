FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1

# ffmpeg: compresses videos bigger than Telegram's 50 MB limit so they can still be sent
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["python", "bot.py"]
