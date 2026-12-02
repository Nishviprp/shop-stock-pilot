FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SSP_DATABASE_URL=sqlite:////app/data/shopstock.db

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install ".[postgres]"
COPY dashboard ./dashboard
COPY .streamlit ./.streamlit
COPY sample_data ./sample_data

RUN useradd --create-home --uid 1000 app && mkdir -p /app/data /app/exports && chown -R app /app
USER app

EXPOSE 8501 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://localhost:8501/_stcore/health')" || exit 1
CMD ["streamlit", "run", "dashboard/app.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true"]
