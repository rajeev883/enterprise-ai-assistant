FROM python:3.13-slim
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/srv/home ANONYMIZED_TELEMETRY=False
RUN useradd --system agents && mkdir -p home data && chown agents home data
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
USER agents
# Puts the small embedding model in the image, so the first run needs no download.
RUN python -c "from app.services import embed; embed(['ready'])" \
  && rm home/.cache/chroma/onnx_models/all-MiniLM-L6-v2/onnx.tar.gz
COPY eval ./eval
COPY migrations ./migrations
EXPOSE 8002
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002"]
