FROM node:22-bookworm-slim
RUN npm install -g @openai/codex@0.180.0 --no-audit --no-fund \
    && codex --version && npm cache clean --force \
    && mkdir -p /run/soul /home/node/.codex \
    && chown node:node /run/soul /home/node/.codex
WORKDIR /opt/soul
COPY --chmod=0644 worker.mjs device.mjs rules.md ./
ENV HOME=/home/node CODEX_HOME=/home/node/.codex
USER node
CMD ["node", "worker.mjs"]
