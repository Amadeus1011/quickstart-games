FROM docker:27-cli

RUN apk add --no-cache python3 py3-flask docker-cli-compose

WORKDIR /app
COPY app.py /app/app.py

EXPOSE 8080
CMD ["python3", "-u", "/app/app.py"]
