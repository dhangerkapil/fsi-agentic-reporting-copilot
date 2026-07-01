FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
COPY prompts/ ./prompts/
RUN useradd -m -u 10001 appuser && chown -R appuser:appuser /app

EXPOSE 8088

USER appuser

# Hosted mode: serve the workflow over the Invocations protocol.
CMD ["python", "-m", "src.host"]
