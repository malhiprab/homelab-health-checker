# HomeLab Health Checker - monitoring API image
FROM python:3.12-slim

# Keep Python lean and logs unbuffered for container stdout.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install dependencies first for better layer caching.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code and default config.
COPY healthcheck/ ./healthcheck/
COPY config.yaml ./config.yaml

# Run as a non-root user.
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8080

# Container-level health probe hits the /health endpoint.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; \
r=urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4); \
sys.exit(0 if r.status==200 else 1)" || exit 1

ENTRYPOINT ["python", "-m", "healthcheck", "-c", "config.yaml", "serve", "--host", "0.0.0.0", "--port", "8080"]
