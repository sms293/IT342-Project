# Slim Linux image keeps your container small and fast to pull in ECS
FROM python:3.11-slim

# Forces Python to print logs immediately so they stream to CloudWatch in real time
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# Install dependencies first so Docker caches this layer when you only edit app.py
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

EXPOSE 5000

# Run 2 worker processes listening on port 5000
CMD ["gunicorn", "--workers", "2", "--bind", "0.0.0.0:5000", "app:app"]