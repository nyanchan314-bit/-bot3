FROM python:3.11-slim

RUN apt-get update && apt-get install -y \
    wget gnupg unzip xvfb fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# Chrome for Testing を取得
RUN wget -q -O /tmp/chrome.zip https://storage.googleapis.com/chrome-for-testing-public/158.0.8127.88/linux64/chrome-linux64.zip \
    && unzip -q /tmp/chrome.zip -d /opt \
    && rm /tmp/chrome.zip \
    && ln -s /opt/chrome-linux64/chrome /usr/local/bin/chrome

ENV CHROME_PATH=/usr/local/bin/chrome
ENV PLAYWRIGHT_BROWSERS_PATH=/opt

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

CMD ["python", "bot.py"]
