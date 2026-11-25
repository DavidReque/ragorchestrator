FROM python:3.12-slim

WORKDIR /app

COPY chunker/pyproject.toml .
RUN pip install --no-cache-dir \
    "pydantic>=2.0,<3.0" \
    "pika>=1.3,<2.0" \
    "psycopg[binary]>=3.2,<4.0"

COPY shared/rag_worker_shared ./rag_worker_shared
COPY chunker/app ./app

RUN useradd --create-home --uid 10002 chunker
USER chunker

CMD ["python", "-m", "app.main"]
