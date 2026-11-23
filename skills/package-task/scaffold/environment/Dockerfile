FROM __IMAGE__

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ __WORKDIR__/
WORKDIR __WORKDIR__
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
