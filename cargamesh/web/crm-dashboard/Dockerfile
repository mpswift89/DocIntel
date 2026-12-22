# Static dashboard. Same-origin /api is proxied to the orchestrator by nginx (HTTP, SSE and WebSocket),
# so the bundle needs no build-time URL. For a split deployment build with --build-arg VITE_API_BASE=https://...
FROM node:22-alpine AS build
WORKDIR /web
COPY package.json package-lock.json ./
# Retries matter: npm silently skips an optional native package it failed to download, and the build then breaks.
RUN npm ci --no-audit --no-fund --fetch-retries=5 --maxsockets=6 \
 && node -e "require('lightningcss'); require('@tailwindcss/oxide')"
COPY . .
ARG VITE_API_BASE=""
ENV VITE_API_BASE=${VITE_API_BASE}
RUN npm run build

FROM nginx:1.27-alpine
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /web/dist /usr/share/nginx/html
ENV ORCHESTRATOR_URL=http://orchestrator:8000 PORT=8080
EXPOSE 8080
