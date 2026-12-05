FROM python:3.12-slim
WORKDIR /srv
RUN pip install --no-cache-dir fastapi uvicorn python-multipart
COPY stand_mock /srv/stand_mock
ENV MOCK_LATENCY=1
EXPOSE 9000
CMD ["uvicorn", "stand_mock.server:app", "--host", "0.0.0.0", "--port", "9000"]
