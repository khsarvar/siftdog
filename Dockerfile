FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .

# Keys made with `siftdog keys create <agent-name>` (`docker exec <container> siftdog keys ...`)
# are kept here, as hashes; until one exists, every request is refused (see keys.py). Mount a
# volume at /data to keep them across containers.
ENV KEY_STORE=/data/keys.json
# Signs the audit log; made at first start (see signing.py).
ENV AUDIT_SIGNING_KEY=/data/audit-signing-key.pem
# Not root: a bug in a parser that reads web pages shouldn't hand out more than this.
RUN useradd --system --uid 10001 --no-create-home siftdog \
    && install -d -o siftdog -g siftdog -m 700 /data
USER siftdog

EXPOSE 8000
CMD ["siftdog", "--host", "0.0.0.0", "--port", "8000"]
