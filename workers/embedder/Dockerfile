FROM python:3.12-slim

WORKDIR /app

COPY embedder/pyproject.toml .
RUN pip install --no-cache-dir \
    "pydantic>=2.0,<3.0" \
    "pika>=1.3,<2.0" \
    "psycopg[binary]>=3.2,<4.0" \
    "pgvector>=0.3,<1.0" \
    "sentence-transformers>=3.0,<6.0"

ENV HF_HOME=/opt/model-cache
ENV SENTENCE_TRANSFORMERS_HOME=/opt/model-cache

RUN python -c "\
from sentence_transformers import SentenceTransformer; \
SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2')"

COPY shared/rag_worker_shared ./rag_worker_shared
COPY embedder/app ./app

RUN useradd --create-home --uid 10003 embedder
RUN chmod -R a+rX /opt/model-cache
USER embedder

CMD ["python", "-m", "app.main"]
