FROM python:3.13-slim
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HF_HOME=/srv/models ANONYMIZED_TELEMETRY=False
COPY requirements-models.txt .
RUN pip install --no-cache-dir -r requirements-models.txt
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Put the models in the image, so starting the service needs no download.
RUN python -c "from sentence_transformers import CrossEncoder, SentenceTransformer; \
SentenceTransformer('BAAI/bge-small-en-v1.5'); CrossEncoder('cross-encoder/ms-marco-MiniLM-L6-v2')"
COPY app ./app
COPY eval ./eval
COPY migrations ./migrations
RUN useradd --system rag && mkdir -p data && chown -R rag data models
USER rag
EXPOSE 8001
# Loading the models takes a while on a slow disk.
# The check starts a new Python, which can take several seconds on a busy computer.
HEALTHCHECK --interval=10s --timeout=15s --retries=5 --start-period=300s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=10)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
