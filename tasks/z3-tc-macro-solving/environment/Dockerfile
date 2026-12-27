FROM localhost/frontierwork/linux:24.04-674b85586e10

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/code/z3/
WORKDIR /root/code/z3
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
