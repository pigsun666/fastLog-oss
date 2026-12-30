FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FASTLOG_OSS_CONTAINER=1 \
    FASTLOG_OSS_HOME=/var/lib/fastlog-oss/instance
WORKDIR /opt/fastlog-oss
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 fastlogoss \
    && useradd --uid 10001 --gid fastlogoss --no-create-home --home-dir /var/lib/fastlog-oss fastlogoss \
    && install -d -o 10001 -g 10001 -m 0700 /var/lib/fastlog-oss/instance /var/lib/fastlog-copies/instances
COPY fastlog/ ./fastlog/
COPY static/ ./static/
USER 10001:10001
EXPOSE 18088
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:18088/api/health', timeout=3).close()"]
ENTRYPOINT ["python", "-m", "fastlog"]
CMD ["serve"]
