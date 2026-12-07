FROM node:lts-alpine

RUN apk add --no-cache git tini \
    && npm install --global pnpm@9

ENV NODE_ENV=production

RUN mkdir -p /app && chown node:node /app
USER node
WORKDIR /app

RUN git clone --depth 1 --branch v4.42.0 https://github.com/NeteaseCloudMusicApiEnhanced/api-enhanced.git /app

RUN pnpm install --frozen-lockfile --prod --ignore-scripts

EXPOSE 3000

ENTRYPOINT ["/sbin/tini", "--"]
CMD ["node", "app.js"]
