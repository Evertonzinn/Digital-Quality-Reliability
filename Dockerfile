# Local homologation image. Browser worker deliberately excluded.
FROM debian:13-slim
ARG DQR_UID=1000
ARG DQR_GID=1000
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-cryptography python3-reportlab ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid "$DQR_GID" dqr && useradd --uid "$DQR_UID" --gid "$DQR_GID" --no-create-home dqr \
    && mkdir -p /app /data && chown dqr:dqr /data
WORKDIR /app
COPY *.py locales.json /app/
COPY frontend/ /app/frontend/
COPY lab/ /app/lab/
USER dqr
ENV PYTHONUNBUFFERED=1 DQR_CONTAINER_STAGING=1
EXPOSE 8095
ENTRYPOINT ["python3", "-B", "tenant_server.py", "--data-dir", "/data"]
CMD ["--container-listen", "--no-background-workers"]
