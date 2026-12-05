FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app /srv/app
COPY web /srv/web
COPY models /srv/models
COPY data/intents.md /srv/data/intents.md
ENV PYTHONUNBUFFERED=1 CLF=tfidf
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
