FROM python:3.11-slim
COPY relay.py /relay.py
USER 65534:65534
ENTRYPOINT ["python3", "-I", "-B", "/relay.py"]
