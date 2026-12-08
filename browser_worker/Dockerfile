FROM mcr.microsoft.com/playwright/python:v1.64.1-noble
RUN python -m pip install --no-cache-dir playwright==1.64.1
COPY worker.py /opt/dqr/worker.py
USER pwuser
ENTRYPOINT ["python", "-I", "/opt/dqr/worker.py"]
