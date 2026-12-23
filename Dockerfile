# Works on linux/arm64 (Oracle Ampere A1) and linux/amd64. Every dependency has a ready-made package for both.
FROM python:3.13-slim
WORKDIR /app
COPY requirements.lock pyproject.toml ./
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.lock
COPY alpha_sentinel ./alpha_sentinel
COPY config ./config
COPY docs/research_results.json ./docs/research_results.json
RUN pip install --no-cache-dir --no-deps -e . && useradd -r -u 10001 sentinel \
    && mkdir /data /backups && chown sentinel /data /backups
USER sentinel
ENV ALPHA_DATA_DIR=/data ALPHA_BACKUP_DIR=/backups PYTHONUNBUFFERED=1
ENTRYPOINT ["alpha-sentinel"]
CMD ["worker"]
