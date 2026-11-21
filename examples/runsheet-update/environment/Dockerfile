FROM localhost/frontierwork/linux:24.04-7a1e0447f4c3

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /workspace/
WORKDIR /workspace
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
