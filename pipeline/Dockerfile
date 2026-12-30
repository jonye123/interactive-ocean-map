# The nightly job for the server. On a Mac it runs straight from your virtual environment instead.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY pipeline/requirements.txt pipeline/requirements.txt
RUN pip install --no-cache-dir -r pipeline/requirements.txt
COPY db db
COPY web/data/*.json web/data/*.geojson web/data/
COPY pipeline pipeline
CMD ["python", "pipeline/nightly.py"]
