# Root Directory for this service is /services/exits. Standard library only.
FROM python:3.13-slim
WORKDIR /app
COPY gateway.py .
USER nobody
ENV PYTHONUNBUFFERED=1
# PORT (health) has no default, like the other services. The proxies are on
# FIRST_PORT (8101), 8102, ... Keep this service private: it asks for no login.
CMD ["python", "gateway.py"]
