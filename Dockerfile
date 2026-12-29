FROM python:3.13-slim AS voice_source
WORKDIR /src
COPY voice/fetch.py voice/sha256.txt ./
RUN python fetch.py

FROM rust:1.93-slim-bookworm AS voice_build
WORKDIR /src
COPY --from=voice_source /src/ .
RUN cargo build --offline --release --features c-api -j 1
COPY voice/recognize.c .
RUN cc -O2 -Iinclude recognize.c target/release/libtinyasr.a -lm -ldl -lpthread -o recognize \
    && strip recognize && ./recognize models/en-ru-uk.tzf models/silero_vad.onnx </dev/null

FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: imageio-ffmpeg==0.6.0
COPY --from=voice_build /src/recognize /src/LICENSE /src/LICENSE-EXCEPTION.md /src/models/en-ru-uk.tzf /src/models/silero_vad.onnx /opt/tinyasr/
COPY . .
ENV PINBOT_HOME=/app
VOLUME /app/data
EXPOSE 8080
CMD ["python", "-m", "pinbot.server"]
