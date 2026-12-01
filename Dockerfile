FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir tzdata && useradd -m app && mkdir /data && chown app /data
COPY bot.py channels.py ./
USER app
CMD ["python", "-u", "bot.py"]
