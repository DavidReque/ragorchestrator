FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml .
RUN pip install --no-cache-dir "pydantic>=2.0,<3.0" "pika>=1.3,<2.0"

COPY app ./app

CMD ["python", "-m", "app.main"]
