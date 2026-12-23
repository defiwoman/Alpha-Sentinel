FROM python:3.13-slim
WORKDIR /app
COPY requirements.lock pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.lock
COPY alpha_sentinel ./alpha_sentinel
COPY config ./config
COPY docs/research_results.json ./docs/research_results.json
RUN pip install --no-cache-dir --no-deps -e . && useradd -r -u 10001 sentinel && mkdir /data && chown sentinel /data
USER sentinel
ENV ALPHA_DATA_DIR=/data PYTHONUNBUFFERED=1
ENTRYPOINT ["alpha-sentinel"]
CMD ["worker"]
