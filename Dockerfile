FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PINBOT_HOME=/app
VOLUME /app/data
EXPOSE 8080
CMD ["python", "-m", "pinbot.server"]
