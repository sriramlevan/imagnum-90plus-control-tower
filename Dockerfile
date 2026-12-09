FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py wsgi.py ./
COPY backend/ backend/
COPY static/ static/
COPY db/ db/
COPY sample_data/ sample_data/

ENV HOST=0.0.0.0
ENV PORT=8000
ENV CONTROL_TOWER_DB=/tmp/control_tower.db

EXPOSE 8000

CMD ["python", "app.py"]
