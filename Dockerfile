FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md AGENTS.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[postgres]"

CMD ["python", "-m", "maxbot"]
