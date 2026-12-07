FROM node:24-alpine

WORKDIR /app

RUN npm install --omit=dev --no-audit --no-fund @yakult-green-tea/qq-music-api@3.3.9 \
    && mkdir -p /app/.auth-state \
    && chown -R node:node /app

ENV NODE_ENV=production \
    PORT=3200 \
    QQ_AUTH_STATE_PATH=/app/.auth-state/qq-device.json \
    QQ_AUTH_SESSION_PATH=/app/.auth-state/qq-sessions.json

USER node

VOLUME ["/app/.auth-state"]
EXPOSE 3200

CMD ["node", "node_modules/@yakult-green-tea/qq-music-api/dist/src/app.js"]
