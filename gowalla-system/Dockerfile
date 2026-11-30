FROM python:3.12.11-slim-bookworm
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY web ./web
COPY db ./db
RUN useradd --uid 10001 --create-home gowalla && mkdir /runtime && chown gowalla /runtime
USER gowalla
ENV PYTHONUNBUFFERED=1 RUNTIME_DIR=/runtime
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
