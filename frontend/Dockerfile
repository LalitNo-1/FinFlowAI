# syntax=docker/dockerfile:1
FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
ARG VITE_API_BASE_URL=/api/v1
# Shows the synthetic demo accounts on the login page. Off unless explicitly enabled (local compose).
ARG VITE_DEMO_MODE=false
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL} VITE_DEMO_MODE=${VITE_DEMO_MODE}
RUN npm run build

# Runs as the unprivileged nginx user (uid 101) on port 8080.
FROM nginxinc/nginx-unprivileged:1.27-alpine
# BACKEND_URL is substituted into the nginx template at container start (envsubst).
ENV BACKEND_URL=http://backend:8000
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY --from=build /app/dist /usr/share/nginx/html
USER 101
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s CMD wget -qO- http://127.0.0.1:8080/healthz || exit 1
