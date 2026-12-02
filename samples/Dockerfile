FROM python:3.11-slim

WORKDIR /app

RUN pip install --no-cache-dir fastapi==0.115.0 uvicorn==0.31.0

COPY samples/ samples/

EXPOSE 8001

CMD ["uvicorn", "samples.target_service:app", "--host", "0.0.0.0", "--port", "8001"]
