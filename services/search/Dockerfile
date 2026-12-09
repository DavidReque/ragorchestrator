FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml ./
COPY app ./app

RUN pip install --no-cache-dir .

ENV HF_HOME=/opt/model-cache
ENV SENTENCE_TRANSFORMERS_HOME=/opt/model-cache

RUN python -c "from sentence_transformers import CrossEncoder, SentenceTransformer; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2', cache_folder='/opt/model-cache'); CrossEncoder('cross-encoder/ms-marco-MiniLM-L-6-v2', cache_folder='/opt/model-cache')"

ENV HF_HUB_OFFLINE=1
ENV TRANSFORMERS_OFFLINE=1

RUN useradd --create-home --uid 10004 search && chmod -R a+rX /opt/model-cache

USER search

EXPOSE 8090

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8090"]
