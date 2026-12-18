FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .

# With no keys set, the server makes one here on its first start instead of refusing to start
# (see keyfile.py). Mount a volume at /data to keep it across containers.
ENV KEY_FILE=/data/api-key
RUN mkdir -p /data

EXPOSE 8000
CMD ["siftdog", "--host", "0.0.0.0", "--port", "8000"]
