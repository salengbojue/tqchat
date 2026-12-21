FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000
ENV TQCHAT_HOST=0.0.0.0 TQCHAT_PORT=8000

CMD ["python", "-m", "app"]
