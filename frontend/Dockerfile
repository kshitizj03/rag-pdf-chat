FROM node:24-alpine AS build
WORKDIR /app
COPY package*.json ./
RUN npm ci --no-audit --no-fund
COPY . .
# read by vite.config.ts, which has the defaults
ARG VITE_API_URL
ARG VITE_MAX_UPLOAD_MB
RUN npm run build

# runs without root and listens on 8080
FROM nginxinc/nginx-unprivileged:1.31.7-alpine
COPY --from=build /app/dist /usr/share/nginx/html
