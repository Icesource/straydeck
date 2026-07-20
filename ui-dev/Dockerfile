FROM python:3.12-slim

WORKDIR /app
COPY bin/cockpit.html bin/workbench-state.js /app/bin/
COPY ui-dev/ /app/ui-dev/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STRAY_MOCK_BIND=0.0.0.0 \
    STRAY_MOCK_PORT=19876

EXPOSE 19876
CMD ["python3", "ui-dev/mock-serve.py"]
