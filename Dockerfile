FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .

# Keys made with `siftdog keys create <agent-name>` (`docker exec <container> siftdog keys ...`)
# are kept here, as hashes; until one exists, every request is refused (see keys.py). Mount a
# volume at /data to keep them across containers.
ENV KEY_STORE=/data/keys.json
RUN mkdir -p /data

EXPOSE 8000
CMD ["siftdog", "--host", "0.0.0.0", "--port", "8000"]
