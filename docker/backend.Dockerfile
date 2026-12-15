FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1
# pick up OS security fixes newer than the base image
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app.py .
USER 10001
CMD ["uvicorn", "app:build", "--factory", "--host", "0.0.0.0", "--port", "8000"]
