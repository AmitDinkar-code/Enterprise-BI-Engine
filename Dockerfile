FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd --create-home --uid 10001 bi && chown -R bi:bi /app
USER bi
EXPOSE 8000
CMD ["python","-m","uvicorn","service.app:create_from_env","--factory","--host","0.0.0.0","--port","8000","--no-access-log","--workers","1"]
