ARG BASE_IMAGE=ghcr.io/anshifa958/xiaomusic:base-latest
# The two API build stages mirror the versions in this project's original Dockerfiles.
FROM node:24-alpine AS qq
WORKDIR /app
COPY vendor/qq-music-api /src/qq-music-api
RUN npm pack /src/qq-music-api --pack-destination /tmp --ignore-scripts \
    && npm install --omit=dev --no-audit --no-fund --ignore-scripts /tmp/*.tgz \
    && find /app/node_modules -type f \
       \( -iname '*.md' -o -iname '*.d.ts' -o -iname '*.map' \) \
       ! -iname 'license*' ! -iname 'licence*' ! -iname 'notice*' \
       ! -iname 'copying*' ! -iname 'attribution*' -delete \
    && mkdir -p /app/.auth-state \
    && chown -R node:node /app

FROM node:lts-alpine AS netease
RUN npm install --global pnpm@9
ENV NODE_ENV=production
RUN mkdir -p /app && chown node:node /app
USER node
WORKDIR /app
COPY --chown=node:node vendor/netease-api /app
RUN pnpm install --frozen-lockfile --prod --ignore-scripts
RUN find /app/node_modules -type f \
    \( -iname '*.md' -o -iname '*.d.ts' -o -iname '*.map' \) \
    ! -iname 'license*' ! -iname 'licence*' ! -iname 'notice*' \
    ! -iname 'copying*' ! -iname 'attribution*' -delete \
    && rm -f /app/README.MD

FROM ${BASE_IMAGE}
COPY --from=qq /app/node_modules /opt/xiaomusic-qq/node_modules
COPY --from=netease /app /opt/xiaomusic-netease
COPY docker/unified/supervisor.py /opt/xiaomusic-supervisor.py
WORKDIR /app
ENTRYPOINT ["/app/.venv/bin/python3", "/opt/xiaomusic-supervisor.py"]
