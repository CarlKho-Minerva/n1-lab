FROM python:3.12-slim
WORKDIR /app
COPY app.py voice_store.py reviewer_auth.py voice.html thoughttrace.py thoughttrace.html ./
COPY fonts/ fonts/
COPY thoughttrace-assets/ thoughttrace-assets/
COPY sample_data/ sample_data/
ENV PORT=8080
EXPOSE 8080
CMD ["python", "-u", "app.py"]
