# One image that serves the page and the API on port 8000.
#   docker build -t gpu-job-broker .
#   docker run --rm -p 8000:8000 gpu-job-broker        then open http://localhost:8000

FROM node:22-slim AS page
WORKDIR /page
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npx ng build

FROM python:3.13-slim
RUN useradd --create-home broker && mkdir /data && chown broker /data
WORKDIR /app
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/broker ./broker
COPY data ./data
COPY --from=page /page/dist/frontend/browser ./page
USER broker
# The database lives in /data; mount a volume there to keep it between containers.
ENV BROKER_DB=/data/broker.db BROKER_UI_DIR=/app/page
EXPOSE 8000
CMD ["uvicorn", "--factory", "broker.api:create_app", "--host", "0.0.0.0", "--port", "8000"]
