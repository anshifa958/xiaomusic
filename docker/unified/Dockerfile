ARG BASE_IMAGE=ghcr.io/anshifa958/xiaomusic:base-latest
# The two API build stages mirror the versions in this project's original Dockerfiles.
FROM node:24-alpine AS qq
WORKDIR /app
RUN npm install --omit=dev --no-audit --no-fund @yakult-green-tea/qq-music-api@3.3.9 \
    && mkdir -p /app/.auth-state \
    && chown -R node:node /app

FROM node:lts-alpine AS netease
RUN apk add --no-cache git tini \
    && npm install --global pnpm@9
ENV NODE_ENV=production
RUN mkdir -p /app && chown node:node /app
USER node
WORKDIR /app
# The upstream v4.42.0 tag was removed; pin the commit used by the deployed image.
RUN git init /app \
    && git remote add origin https://github.com/NeteaseCloudMusicApiEnhanced/api-enhanced.git \
    && git fetch --depth 1 origin 11a015de74234c6148b04805637c5e3ce0899da8 \
    && git checkout --detach FETCH_HEAD
RUN pnpm install --frozen-lockfile --prod --ignore-scripts
# Git history and repository tooling are not needed by the running API.
RUN rm -rf .git .github .codegraph module_example

FROM ${BASE_IMAGE}
COPY --from=qq /app/node_modules /opt/xiaomusic-qq/node_modules
COPY --from=netease /app /opt/xiaomusic-netease
COPY docker/unified/supervisor.py /opt/xiaomusic-supervisor.py
WORKDIR /app
ENTRYPOINT ["/app/.venv/bin/python3", "/opt/xiaomusic-supervisor.py"]
