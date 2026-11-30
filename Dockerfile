FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SISGYM_PATH=/app/sisgym_orm \
    BOT_DIR=/app/whatsapp_bot

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    gnupg \
    git \
    ffmpeg \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY sisgym_orm/requirements.txt /app/sisgym_orm/requirements.txt
RUN pip install --no-cache-dir -r /app/sisgym_orm/requirements.txt

COPY whatsapp_bot/package.json /app/whatsapp_bot/package.json
RUN cd /app/whatsapp_bot && npm install --no-audit --no-fund

COPY . /app

EXPOSE 10000
CMD ["node", "/app/whatsapp_bot/index.js"]
