FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bridge.py discover.py artfetch.py activity.py ./
COPY static ./static
VOLUME /app/data
EXPOSE 8787
CMD ["python", "bridge.py"]
