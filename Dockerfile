FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY wonderfacts wonderfacts
COPY models.toml .
ENV CACHE_DIR=/tmp/wonderfacts-cache
CMD ["sh", "-c", "uvicorn wonderfacts.api:app --host 0.0.0.0 --port ${PORT:-8000} --no-access-log"]
