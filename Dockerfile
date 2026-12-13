FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py index.html ./
ENV PORT=8080
ENV STATUS_DB_PATH=/data/status.sqlite3
VOLUME ["/data"]
EXPOSE 8080
CMD ["python", "server.py"]
