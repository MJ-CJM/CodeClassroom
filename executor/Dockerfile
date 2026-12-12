ARG APP_IMAGE=codeclassroom-api:local
FROM ${APP_IMAGE}
USER root
COPY executor/requirements.txt /app/executor-requirements.txt
RUN pip install --no-cache-dir -r /app/executor-requirements.txt
RUN mkdir -p /data && chown 10001:10001 /data
COPY executor/gateway.py /app/gateway.py
USER 10001:10001
CMD ["uvicorn", "gateway:app", "--host", "0.0.0.0", "--port", "9000", "--no-access-log"]
