FROM node:22-bookworm-slim AS axe
WORKDIR /opt/axe
RUN npm install --ignore-scripts --no-audit --no-fund --save-exact axe-core@4.14.1
FROM mcr.microsoft.com/playwright/python:v1.64.1-noble
RUN python -m pip install --no-cache-dir playwright==1.64.1
COPY --from=axe /opt/axe/node_modules/axe-core/axe.min.js /opt/dqr/axe.min.js
COPY --from=axe /opt/axe/node_modules/axe-core/LICENSE /opt/dqr/axe-LICENSE
COPY worker.py audit.py selftest.py /opt/dqr/
USER pwuser
ENTRYPOINT ["python", "-I", "/opt/dqr/worker.py"]
