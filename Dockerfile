FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends gcc && rm -rf /var/lib/apt/lists/*
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && echo "DEPS_OK"
RUN python -c "import yaml; import ccxt; import httpx; import numpy; import yfinance; print('IMPORTS_OK')"
COPY hermes_trading ./hermes_trading
# Marker file baked into the image layer.  When the Railway volume bind-mounts
# over /app/state, this marker disappears — confirming the mount is active.
RUN mkdir -p /app/state && touch /app/state/.image_marker
ENV HERMES_TRADING_MODE=paper
ENV PYTHONUNBUFFERED=1
CMD ["python", "-u", "-m", "hermes_trading.run", "--asset", "BTC/USDT,ETH/USDT"]
