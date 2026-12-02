FROM python:3.13-slim
WORKDIR /app
ENV PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py orchestration.py web.py accounts.py ./
COPY frontend ./frontend
EXPOSE 8088
CMD ["python", "main.py"]
