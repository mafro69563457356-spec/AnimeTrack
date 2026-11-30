FROM python:3.12-slim
WORKDIR /app
COPY server.py ./
COPY docs ./docs
RUN mkdir -p /app/data
ENV HOST=0.0.0.0 PORT=8765 ANIMETRACK_DB=/app/data/animetrack.sqlite3 ANIMETRACK_SECURE_COOKIE=1
EXPOSE 8765
VOLUME ["/app/data"]
CMD ["python","server.py"]
