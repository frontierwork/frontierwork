FROM __IMAGE__

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /workspace/
WORKDIR /workspace
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
