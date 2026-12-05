FROM python:3.12.16-slim
WORKDIR /srv
COPY stand_mock/requirements.txt /srv/requirements.txt
RUN pip install --no-cache-dir -r /srv/requirements.txt
COPY stand_mock /srv/stand_mock
ENV MOCK_LATENCY=1
EXPOSE 9000
CMD ["uvicorn", "stand_mock.server:app", "--host", "0.0.0.0", "--port", "9000"]
