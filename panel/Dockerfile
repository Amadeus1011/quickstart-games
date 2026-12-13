ARG PANEL_BASE_IMAGE=docker:27-cli
FROM ${PANEL_BASE_IMAGE}

RUN apk add --no-cache python3 py3-flask docker-cli-compose

WORKDIR /app
COPY app.py /app/app.py
COPY assets/ /app/assets/

EXPOSE 8080
CMD ["python3", "-u", "/app/app.py"]
