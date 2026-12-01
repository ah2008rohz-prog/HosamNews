FROM python:3.13-slim
WORKDIR /app
COPY server.py index.html ./
RUN useradd -m news
USER news
ENV PYTHONUNBUFFERED=1 PORT=8080
EXPOSE 8080
CMD ["python", "server.py"]
