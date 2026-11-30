FROM node:22-alpine
ARG NPM_CONFIG_REGISTRY
WORKDIR /app
RUN npm init -y >/dev/null && npm i --no-audit --no-fund express@4 && node -e "require('express'); console.log('express ok')"
