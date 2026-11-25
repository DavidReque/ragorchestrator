FROM python:3.12-slim

WORKDIR /app

COPY parser/pyproject.toml .
RUN pip install --no-cache-dir \
    "pydantic>=2.0,<3.0" \
    "pika>=1.3,<2.0" \
    "pymupdf>=1.24,<2.0" \
    "psycopg[binary]>=3.2,<4.0"

COPY shared/rag_worker_shared ./rag_worker_shared
COPY parser/app ./app

RUN useradd --create-home --uid 10001 parser
USER parser

CMD ["python", "-m", "app.main"]
