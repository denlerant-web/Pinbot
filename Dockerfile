FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: imageio-ffmpeg==0.6.0
COPY . .
ENV PINBOT_HOME=/app
VOLUME /app/data
EXPOSE 8080
CMD ["python", "-m", "pinbot.server"]
